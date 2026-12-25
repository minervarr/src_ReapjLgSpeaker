#pragma once

// LG XBOOM SPP frame codec.
//
// Wire format (PROTOCOL.md):
//
//   41 54 <model> <cmd> <len> <payload...> <checksum>
//   checksum = (-(len + sum(payload))) & 0xFF
//
// The codec is transport-free. It never touches a socket, a clock or a file,
// which keeps it usable from any platform and easy to test.

#include "xboom/types.hpp"

#include <array>
#include <cstddef>
#include <cstdint>
#include <string>
#include <vector>

namespace xboom {

inline constexpr Byte kMagicA = 0x41; // 'A'
inline constexpr Byte kMagicT = 0x54; // 'T'
inline constexpr std::size_t kMaxPayloadSize = 255;
inline constexpr std::size_t kFrameHeaderSize = 5;  // magic + model + cmd + len
inline constexpr std::size_t kMinimumFrameSize = 6; // header + checksum

struct Frame {
  Byte model = 0;
  Byte cmd = 0;
  std::vector<Byte> payload;
  std::vector<Byte> raw;
  bool checksum_ok = false;
};

struct ParseResult {
  std::vector<Frame> frames;
  // Bytes that do not yet form a complete frame. They always start at the
  // first byte of a candidate frame (or at a lone 'A' that may start one).
  std::vector<Byte> remainder;
};

// Computes the frame checksum over the payload length and payload bytes.
Byte checksum(std::size_t length, ByteSpan payload) noexcept;

// Builds one frame. Throws std::invalid_argument when the payload is longer
// than 255 bytes, which cannot be represented by the one-byte length field.
std::vector<Byte> build_frame(Byte model, Byte cmd, ByteSpan payload = {});

// Parses every complete frame in `buffer`. Garbage between frames is skipped.
// A frame with a bad checksum is returned with checksum_ok == false; the
// caller decides whether to trust it.
ParseResult parse_stream(ByteSpan buffer);

// Stateful form of parse_stream for repeated socket reads.
//
// feed() appends bytes and returns all newly completed frames. The internal
// buffer is bounded: an incomplete candidate can never grow beyond 261 bytes,
// and garbage without a magic prefix is discarded except for a trailing 'A'.
class FrameParser {
public:
  std::vector<Frame> feed(ByteSpan chunk);
  void reset() noexcept;
  const std::vector<Byte>& buffered() const noexcept {
    return buffer_;
  }

private:
  std::vector<Byte> buffer_;
};

// The keepalive the official app sends every three seconds.
ByteSpan keepalive_bytes() noexcept;
Frame make_keepalive_frame();

// Lowercase, space-separated hex for logs and tests. An empty span becomes "".
std::string to_hex(ByteSpan bytes);

} // namespace xboom
