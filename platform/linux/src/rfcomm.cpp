#include "xboom/platform/linux/rfcomm.hpp"

#include "xboom/frame.hpp"

#include <bluetooth/bluetooth.h>
#include <bluetooth/rfcomm.h>
#include <fcntl.h>
#include <poll.h>
#include <sys/socket.h>
#include <sys/types.h>
#include <unistd.h>

#include <algorithm>
#include <array>
#include <cerrno>
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <memory>
#include <optional>
#include <sstream>
#include <string>
#include <utility>
#include <vector>

namespace xboom::platform::linux_os {
namespace {

std::string system_error_text(int error) {
  if (error == 0) {
    return {};
  }
  return std::string(std::strerror(error));
}

int timeout_milliseconds(std::chrono::milliseconds timeout) noexcept {
  if (timeout.count() <= 0) {
    return 0;
  }
  constexpr long long kMaximum = 60'000;
  return static_cast<int>(std::min<long long>(timeout.count(), kMaximum));
}

} // namespace

RfcommError::RfcommError(RfcommErrorCode code, const std::string& message,
                         int system_error)
    : std::runtime_error(message), code_(code), system_error_(system_error) {}

RfcommTransport::RfcommTransport(int fd) noexcept : fd_(fd) {}

RfcommTransport::~RfcommTransport() {
  close();
}

std::unique_ptr<RfcommTransport>
RfcommTransport::connect(const BluetoothAddress& address, int channel,
                         std::chrono::milliseconds timeout) {
  if (channel < 1 || channel > 30) {
    throw RfcommError(RfcommErrorCode::InvalidChannel,
                      "RFCOMM channel must be 1..30");
  }

  const int fd =
      ::socket(AF_BLUETOOTH, SOCK_STREAM | SOCK_CLOEXEC, BTPROTO_RFCOMM);
  if (fd < 0) {
    const int error = errno;
    throw RfcommError(
        RfcommErrorCode::SocketCreate,
        "cannot create RFCOMM socket: " + system_error_text(error), error);
  }

  sockaddr_rc remote{};
  remote.rc_family = AF_BLUETOOTH;
  remote.rc_channel = static_cast<std::uint8_t>(channel);
  const std::array<Byte, 6>& bytes = address.bytes();
  for (std::size_t index = 0; index < bytes.size(); ++index) {
    remote.rc_bdaddr.b[index] = bytes[bytes.size() - 1 - index];
  }

  const int original_flags = ::fcntl(fd, F_GETFL, 0);
  if (original_flags < 0 ||
      ::fcntl(fd, F_SETFL, original_flags | O_NONBLOCK) < 0) {
    const int error = errno;
    ::close(fd);
    throw RfcommError(
        RfcommErrorCode::Connect,
        "cannot configure RFCOMM socket: " + system_error_text(error), error);
  }

  int result;
  do {
    result =
        ::connect(fd, reinterpret_cast<sockaddr*>(&remote), sizeof(remote));
  } while (result < 0 && errno == EINTR);

  if (result < 0 && errno != EINPROGRESS) {
    const int error = errno;
    ::close(fd);
    throw RfcommError(RfcommErrorCode::Connect,
                      "RFCOMM connect failed: " + system_error_text(error),
                      error);
  }

  if (result < 0) {
    pollfd descriptor{fd, POLLOUT, 0};
    int poll_result;
    do {
      poll_result = ::poll(&descriptor, 1, timeout_milliseconds(timeout));
    } while (poll_result < 0 && errno == EINTR);

    if (poll_result == 0) {
      ::close(fd);
      throw RfcommError(RfcommErrorCode::Connect, "RFCOMM connect timed out",
                        ETIMEDOUT);
    }
    if (poll_result < 0) {
      const int error = errno;
      ::close(fd);
      throw RfcommError(
          RfcommErrorCode::Connect,
          "RFCOMM connect poll failed: " + system_error_text(error), error);
    }

    int socket_error = 0;
    socklen_t length = sizeof(socket_error);
    if (::getsockopt(fd, SOL_SOCKET, SO_ERROR, &socket_error, &length) < 0) {
      const int error = errno;
      ::close(fd);
      throw RfcommError(
          RfcommErrorCode::Connect,
          "RFCOMM connect status failed: " + system_error_text(error), error);
    }
    if (socket_error != 0) {
      ::close(fd);
      throw RfcommError(RfcommErrorCode::Connect,
                        "RFCOMM connect failed: " +
                            system_error_text(socket_error),
                        socket_error);
    }
  }

  if (::fcntl(fd, F_SETFL, original_flags) < 0) {
    const int error = errno;
    ::close(fd);
    throw RfcommError(RfcommErrorCode::Connect,
                      "cannot restore RFCOMM socket flags: " +
                          system_error_text(error),
                      error);
  }

  return std::unique_ptr<RfcommTransport>(new RfcommTransport(fd));
}

IoResult RfcommTransport::send_all(ByteSpan data) {
  const int fd = fd_.load();
  if (fd < 0) {
    return {IoStatus::Closed, 0, 0};
  }

  std::size_t sent = 0;
  while (sent < data.size()) {
    const ssize_t written =
        ::send(fd, data.data() + sent, data.size() - sent, MSG_NOSIGNAL);
    if (written < 0) {
      if (errno == EINTR) {
        continue;
      }
      if (errno == EPIPE || errno == ENOTCONN || errno == EBADF) {
        return {IoStatus::Closed, sent, errno};
      }
      return {IoStatus::Error, sent, errno};
    }
    if (written == 0) {
      return {IoStatus::Closed, sent, 0};
    }
    sent += static_cast<std::size_t>(written);
  }
  return {IoStatus::Ok, sent, 0};
}

IoResult RfcommTransport::receive_some(MutableByteSpan buffer,
                                       std::chrono::milliseconds timeout) {
  const int fd = fd_.load();
  if (fd < 0) {
    return {IoStatus::Closed, 0, 0};
  }
  if (buffer.empty()) {
    return {IoStatus::Ok, 0, 0};
  }

  pollfd descriptor{fd, static_cast<short>(POLLIN | POLLERR | POLLHUP), 0};
  int result;
  do {
    result = ::poll(&descriptor, 1, timeout_milliseconds(timeout));
  } while (result < 0 && errno == EINTR);

  if (result == 0) {
    return {IoStatus::Timeout, 0, 0};
  }
  if (result < 0) {
    return {IoStatus::Error, 0, errno};
  }
  if ((descriptor.revents & POLLNVAL) != 0) {
    return {IoStatus::Closed, 0, 0};
  }

  ssize_t received;
  do {
    received = ::recv(fd, buffer.data(), buffer.size(), 0);
  } while (received < 0 && errno == EINTR);

  if (received < 0) {
    if (errno == ENOTCONN || errno == EBADF) {
      return {IoStatus::Closed, 0, errno};
    }
    return {IoStatus::Error, 0, errno};
  }
  if (received == 0) {
    return {IoStatus::Closed, 0, 0};
  }
  return {IoStatus::Ok, static_cast<std::size_t>(received), 0};
}

void RfcommTransport::close() noexcept {
  const int fd = fd_.exchange(-1);
  if (fd < 0) {
    return;
  }
  ::shutdown(fd, SHUT_RDWR);
  ::close(fd);
}

bool RfcommTransport::is_open() const noexcept {
  return fd_.load() >= 0;
}

std::vector<int> channel_plan(const ConnectOptions& options) {
  if (options.channel.has_value()) {
    const int channel = *options.channel;
    if (channel < 1 || channel > 30) {
      throw RfcommError(RfcommErrorCode::InvalidChannel,
                        "RFCOMM channel must be 1..30");
    }
    return {channel};
  }

  std::vector<int> plan;
  const auto add = [&plan](int channel) {
    if (channel < 1 || channel > 30) {
      return;
    }
    if (std::find(plan.begin(), plan.end(), channel) == plan.end()) {
      plan.push_back(channel);
    }
  };

  for (const int channel : options.preferred_channels) {
    add(channel);
  }
  if (options.scan_all) {
    for (int channel = 1; channel <= 30; ++channel) {
      add(channel);
    }
  }

  if (plan.empty()) {
    throw RfcommError(RfcommErrorCode::InvalidChannel,
                      "no valid RFCOMM channels to try");
  }
  return plan;
}

bool probe_protocol(ITransport& transport, std::chrono::milliseconds timeout,
                    std::vector<Byte>* received) {
  if (received != nullptr) {
    received->clear();
  }

  const IoResult sent = transport.send_all(keepalive_bytes());
  if (!sent.ok()) {
    return false;
  }

  FrameParser parser;
  std::array<Byte, 1024> buffer{};
  const auto deadline = Clock::now() + timeout;

  while (Clock::now() < deadline) {
    auto remaining = std::chrono::duration_cast<std::chrono::milliseconds>(
        deadline - Clock::now());
    if (remaining.count() <= 0) {
      break;
    }
    const auto slice = std::min(remaining, std::chrono::milliseconds(200));
    const IoResult read = transport.receive_some(
        MutableByteSpan(buffer.data(), buffer.size()), slice);
    if (read.status == IoStatus::Timeout) {
      continue;
    }
    if (!read.ok() || read.bytes == 0) {
      return false;
    }
    if (received != nullptr) {
      received->insert(received->end(), buffer.begin(),
                       buffer.begin() +
                           static_cast<std::ptrdiff_t>(read.bytes));
    }
    const std::vector<Frame> frames =
        parser.feed(ByteSpan(buffer.data(), read.bytes));
    for (const Frame& frame : frames) {
      if (frame.checksum_ok) {
        return true;
      }
    }
  }
  return false;
}

ConnectedSpeaker connect_speaker(const ConnectOptions& options) {
  const std::vector<int> channels = channel_plan(options);
  std::ostringstream tried;
  bool first = true;

  for (const int channel : channels) {
    try {
      std::unique_ptr<RfcommTransport> transport = RfcommTransport::connect(
          options.address, channel, options.connect_timeout);

      // An explicit channel is the caller's decision; do not second-guess it.
      if (options.channel.has_value()) {
        return {std::move(transport), channel, {}};
      }

      std::vector<Byte> received;
      if (probe_protocol(*transport, options.probe_timeout, &received)) {
        return {std::move(transport), channel, std::move(received)};
      }
      transport->close();
      if (!first) {
        tried << "; ";
      }
      tried << channel << ": no AT reply";
    } catch (const RfcommError& error) {
      if (options.channel.has_value()) {
        throw;
      }
      if (!first) {
        tried << "; ";
      }
      tried << channel << ": " << error.what();
    }
    first = false;
  }

  throw RfcommError(RfcommErrorCode::NoChannel,
                    "no usable RFCOMM channel on " +
                        options.address.to_string() + " (" + tried.str() + ")");
}

} // namespace xboom::platform::linux_os
