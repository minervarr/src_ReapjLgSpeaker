#pragma once

// Byte-stream transport boundary.
//
// The core never includes a platform socket header. Linux/BlueZ and Android
// each implement this interface. The runner relies on the close() contract:
// close() must be callable from another thread and must wake a blocked
// receive_some() promptly.

#include "xboom/types.hpp"

#include <chrono>
#include <cstddef>

namespace xboom {

enum class IoStatus : Byte {
  Ok,
  Timeout,
  Closed,
  Error,
};

struct IoResult {
  IoStatus status = IoStatus::Ok;
  std::size_t bytes = 0;
  int system_error = 0;

  bool ok() const noexcept {
    return status == IoStatus::Ok;
  }
};

class ITransport {
public:
  virtual ~ITransport() = default;

  // Sends the whole span. Returns Ok only when all bytes were accepted.
  virtual IoResult send_all(ByteSpan data) = 0;

  // Waits up to `timeout` for bytes. Returns Ok with bytes > 0 on success,
  // Timeout when nothing arrived, Closed at end of stream, Error otherwise.
  virtual IoResult receive_some(MutableByteSpan buffer,
                                std::chrono::milliseconds timeout) = 0;

  // Idempotent and safe to call from another thread. After this call,
  // is_open() must be false and a blocked receive_some() must wake.
  virtual void close() noexcept = 0;

  virtual bool is_open() const noexcept = 0;
};

} // namespace xboom
