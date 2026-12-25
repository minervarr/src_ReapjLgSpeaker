#pragma once

// Optional background I/O around Session.
//
// SessionRunner owns one transport and one Session. It starts a reader thread
// and a keepalive timer, serializes writes, and forwards parsed frames to the
// application. Applications that already have an event loop can use Session
// directly and skip this class.
//
// Threading rules:
//   - session() is thread-safe (Session synchronizes internally).
//   - while the runner is started, the reader owns the received byte stream;
//     do not call session().ingest() manually. Use snapshot() for reads and
//     send() for writes. Feed handshake bytes before start().
//   - on_frame/on_closed/on_error run on the runner's reader/timer threads.
//   - callbacks must not call stop() or destroy the runner synchronously.
//   - stop() may be called from any other thread and is idempotent.

#include "xboom/session.hpp"
#include "xboom/transport.hpp"

#include <atomic>
#include <chrono>
#include <condition_variable>
#include <functional>
#include <memory>
#include <mutex>
#include <thread>

namespace xboom {

struct RunnerCallbacks {
  std::function<void(const Frame&)> on_frame;
  std::function<void()> on_closed;
  std::function<void(const IoResult&)> on_error;
};

class SessionRunner {
public:
  // Throws std::invalid_argument when `transport` is null.
  SessionRunner(std::unique_ptr<ITransport> transport,
                SessionConfig config = {}, RunnerCallbacks callbacks = {});
  ~SessionRunner();

  SessionRunner(const SessionRunner&) = delete;
  SessionRunner& operator=(const SessionRunner&) = delete;
  SessionRunner(SessionRunner&&) = delete;
  SessionRunner& operator=(SessionRunner&&) = delete;

  // Throws std::logic_error when the transport is closed.
  void start();

  // Idempotent. Closes the transport, wakes both threads and joins them.
  void stop() noexcept;

  bool running() const noexcept {
    return running_.load();
  }

  Session& session() noexcept {
    return session_;
  }
  const Session& session() const noexcept {
    return session_;
  }
  SessionState snapshot() const {
    return session_.snapshot();
  }

  // Serializes the frame and sends it. Counts tx on success.
  IoResult send(const Frame& frame);

  // Sends exact bytes without changing learned state or tx counters.
  IoResult send_raw(ByteSpan bytes);

private:
  IoResult send_bytes(ByteSpan bytes, const Frame* frame);
  void reader_loop();
  void timer_loop();
  void report_error(const IoResult& error);
  void notify_closed();
  std::chrono::milliseconds timer_interval() const noexcept;

  std::unique_ptr<ITransport> transport_;
  Session session_;
  SessionConfig config_;
  RunnerCallbacks callbacks_;

  std::atomic<bool> running_{false};
  std::atomic<bool> stop_{false};
  std::atomic<bool> closed_notified_{false};

  std::thread reader_;
  std::thread timer_;

  std::mutex send_mutex_;
  std::mutex wake_mutex_;
  std::condition_variable wake_cv_;
};

} // namespace xboom
