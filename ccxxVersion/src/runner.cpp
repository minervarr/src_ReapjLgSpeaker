#include "xboom/runner.hpp"

#include <algorithm>
#include <array>
#include <chrono>
#include <cstddef>
#include <stdexcept>
#include <utility>
#include <vector>

namespace xboom {

SessionRunner::SessionRunner(std::unique_ptr<ITransport> transport,
                             SessionConfig config, RunnerCallbacks callbacks)
    : transport_(std::move(transport)), session_(config), config_(config),
      callbacks_(std::move(callbacks)) {
  if (!transport_) {
    throw std::invalid_argument("SessionRunner requires a transport");
  }
}

SessionRunner::~SessionRunner() {
  stop();
}

void SessionRunner::start() {
  if (running_.exchange(true)) {
    return;
  }
  if (!transport_->is_open()) {
    running_.store(false);
    throw std::logic_error("SessionRunner transport is not open");
  }

  stop_.store(false);
  closed_notified_.store(false);
  try {
    reader_ = std::thread(&SessionRunner::reader_loop, this);
    timer_ = std::thread(&SessionRunner::timer_loop, this);
  } catch (...) {
    stop_.store(true);
    transport_->close();
    if (reader_.joinable()) {
      reader_.join();
    }
    if (timer_.joinable()) {
      timer_.join();
    }
    running_.store(false);
    throw;
  }
}

void SessionRunner::stop() noexcept {
  {
    // Store under the same mutex the timer waits on. Together with the
    // predicate this makes the wakeup unconditional even if stop() runs
    // between the timer's predicate check and its wait.
    std::lock_guard<std::mutex> lock(wake_mutex_);
    stop_.store(true);
  }
  wake_cv_.notify_all();
  if (transport_) {
    transport_->close();
  }

  const auto self = std::this_thread::get_id();
  if (reader_.joinable() && reader_.get_id() != self) {
    reader_.join();
  }
  if (timer_.joinable() && timer_.get_id() != self) {
    timer_.join();
  }
  running_.store(false);
}

IoResult SessionRunner::send(const Frame& frame) {
  const std::vector<Byte> raw =
      build_frame(frame.model, frame.cmd, frame.payload);
  return send_bytes(ByteSpan(raw), &frame);
}

IoResult SessionRunner::send_raw(ByteSpan bytes) {
  return send_bytes(bytes, nullptr);
}

IoResult SessionRunner::send_bytes(ByteSpan bytes, const Frame* frame) {
  if (!transport_) {
    return {IoStatus::Closed, 0, 0};
  }

  IoResult result;
  {
    std::lock_guard<std::mutex> lock(send_mutex_);
    result = transport_->send_all(bytes);
  }
  if (result.ok() && frame != nullptr) {
    session_.note_sent(*frame);
  }
  return result;
}

void SessionRunner::reader_loop() {
  std::array<Byte, 4096> buffer{};

  while (!stop_.load()) {
    const IoResult received =
        transport_->receive_some(MutableByteSpan(buffer.data(), buffer.size()),
                                 std::chrono::milliseconds(250));

    if (received.status == IoStatus::Timeout) {
      continue;
    }
    if (received.status == IoStatus::Closed) {
      if (!stop_.load()) {
        notify_closed();
      }
      break;
    }
    if (received.status == IoStatus::Error) {
      if (!stop_.load()) {
        report_error(received);
      }
      break;
    }
    if (received.bytes == 0) {
      continue;
    }

    IngestResult ingested =
        session_.ingest(ByteSpan(buffer.data(), received.bytes), Clock::now());

    for (const Frame& frame : ingested.frames) {
      if (callbacks_.on_frame) {
        callbacks_.on_frame(frame);
      }
    }
    for (const Frame& frame : ingested.automatic_outbound) {
      const IoResult sent = send(frame);
      if (!sent.ok()) {
        report_error(sent);
        if (sent.status == IoStatus::Closed) {
          if (!stop_.load()) {
            notify_closed();
          }
          stop_.store(true);
          break;
        }
      }
    }
  }
}

void SessionRunner::timer_loop() {
  std::unique_lock<std::mutex> lock(wake_mutex_);

  while (!stop_.load()) {
    lock.unlock();
    const std::optional<Frame> keepalive = session_.poll(Clock::now());
    if (keepalive.has_value()) {
      const IoResult sent = send(*keepalive);
      if (!sent.ok()) {
        report_error(sent);
        if (sent.status == IoStatus::Closed) {
          if (!stop_.load()) {
            notify_closed();
          }
          stop_.store(true);
          break;
        }
      }
    }
    lock.lock();
    wake_cv_.wait_for(lock, timer_interval(), [this] { return stop_.load(); });
  }
}

void SessionRunner::notify_closed() {
  if (closed_notified_.exchange(true)) {
    return;
  }
  if (callbacks_.on_closed) {
    callbacks_.on_closed();
  }
}

void SessionRunner::report_error(const IoResult& error) {
  if (callbacks_.on_error) {
    callbacks_.on_error(error);
  }
}

std::chrono::milliseconds SessionRunner::timer_interval() const noexcept {
  const auto interval = config_.keepalive_interval;
  return interval.count() > 0 ? interval : std::chrono::milliseconds(1);
}

} // namespace xboom
