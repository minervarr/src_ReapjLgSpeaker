#pragma once

// Linux/BlueZ RFCOMM transport.
//
// This is the only layer that knows about AF_BLUETOOTH, sockaddr_rc or
// Bluetooth channel numbers. The core sees only ITransport and bytes.

#include "xboom/transport.hpp"
#include "xboom/types.hpp"

#include <atomic>
#include <chrono>
#include <cstddef>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <vector>

// `linux_os`, not `linux`: GCC defines the `linux` macro in GNU modes and
// consumers often compile without setting -std=c++17. Keeping the namespace
// token distinct avoids a surprising preprocessor collision at the include
// boundary.
namespace xboom::platform::linux_os {

enum class RfcommErrorCode : Byte {
  InvalidChannel,
  SocketCreate,
  Connect,
  NoProtocolReply,
  NoChannel,
};

class RfcommError : public std::runtime_error {
public:
  RfcommError(RfcommErrorCode code, const std::string& message,
              int system_error = 0);

  RfcommErrorCode code() const noexcept {
    return code_;
  }
  int system_error() const noexcept {
    return system_error_;
  }

private:
  RfcommErrorCode code_;
  int system_error_;
};

class RfcommTransport final : public ITransport {
public:
  ~RfcommTransport() override;

  // Opens one RFCOMM channel and returns a connected transport. Throws
  // RfcommError on failure. The caller chooses the channel; channel probing
  // lives in connect_speaker().
  static std::unique_ptr<RfcommTransport>
  connect(const BluetoothAddress& address, int channel,
          std::chrono::milliseconds timeout);

  IoResult send_all(ByteSpan data) override;
  IoResult receive_some(MutableByteSpan buffer,
                        std::chrono::milliseconds timeout) override;
  void close() noexcept override;
  bool is_open() const noexcept override;

  int native_handle() const noexcept {
    return fd_.load();
  }

private:
  explicit RfcommTransport(int fd) noexcept;

  std::atomic<int> fd_;
};

struct ConnectOptions {
  BluetoothAddress address;
  std::optional<int> channel;
  std::vector<int> preferred_channels = {1, 2, 4, 13};
  bool scan_all = true;
  std::chrono::milliseconds connect_timeout{8000};
  std::chrono::milliseconds probe_timeout{1500};
};

struct ConnectedSpeaker {
  std::unique_ptr<RfcommTransport> transport;
  int channel = 0;
  // Bytes read while probing, including a possible App Connect frame. Feed
  // them to Session before the runner starts so the handshake is not lost.
  std::vector<Byte> initial_bytes;
};

// CH-1..CH-30, in the order connect_speaker() will try them. An explicit
// channel yields exactly that channel. Otherwise preferred channels come
// first and (when scan_all) the rest follow.
std::vector<int> channel_plan(const ConnectOptions& options);

// Sends the keepalive and waits for any valid AT frame. Returns all bytes
// received in `received` so the caller can replay them to its session.
bool probe_protocol(ITransport& transport, std::chrono::milliseconds timeout,
                    std::vector<Byte>* received = nullptr);

// Probes known channels first, then optionally scans 1..30. Each candidate
// must answer the keepalive with a valid frame. An explicit channel is
// trusted without probing and returns an empty initial_bytes.
ConnectedSpeaker connect_speaker(const ConnectOptions& options);

} // namespace xboom::platform::linux_os
