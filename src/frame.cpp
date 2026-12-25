#include "xboom/frame.hpp"

#include <algorithm>
#include <array>
#include <cstddef>
#include <cstdint>
#include <stdexcept>
#include <string>
#include <vector>

namespace xboom {
namespace {

constexpr std::array<Byte, 6> kKeepalive = {kMagicA, kMagicT, 0x00,
                                            0x0B,    0x00,    0x00};
constexpr char kHexDigits[] = "0123456789abcdef";
constexpr std::size_t kNoPosition = static_cast<std::size_t>(-1);

std::size_t find_magic(const std::vector<Byte>& buffer,
                       std::size_t from) noexcept {
  if (buffer.size() < 2 || from >= buffer.size()) {
    return kNoPosition;
  }
  for (std::size_t index = from; index + 1 < buffer.size(); ++index) {
    if (buffer[index] == kMagicA && buffer[index + 1] == kMagicT) {
      return index;
    }
  }
  return kNoPosition;
}

Frame parse_one(const std::vector<Byte>& buffer, std::size_t offset,
                std::size_t length) {
  const std::size_t total = kMinimumFrameSize + length;
  Frame frame;
  frame.raw.assign(buffer.begin() + static_cast<std::ptrdiff_t>(offset),
                   buffer.begin() +
                       static_cast<std::ptrdiff_t>(offset + total));
  frame.model = frame.raw[2];
  frame.cmd = frame.raw[3];
  frame.payload.assign(frame.raw.begin() + 5,
                       frame.raw.begin() + 5 +
                           static_cast<std::ptrdiff_t>(length));
  const Byte expected = checksum(length, ByteSpan(frame.payload));
  frame.checksum_ok = expected == frame.raw[5 + length];
  return frame;
}

} // namespace

Byte checksum(std::size_t length, ByteSpan payload) noexcept {
  std::uint32_t sum = static_cast<std::uint32_t>(length);
  for (const Byte byte : payload) {
    sum += byte;
  }
  return static_cast<Byte>((0U - sum) & 0xFFU);
}

std::vector<Byte> build_frame(Byte model, Byte cmd, ByteSpan payload) {
  if (payload.size() > kMaxPayloadSize) {
    throw std::invalid_argument("frame payload must be 0..255 bytes");
  }

  std::vector<Byte> frame;
  frame.reserve(kMinimumFrameSize + payload.size());
  frame.push_back(kMagicA);
  frame.push_back(kMagicT);
  frame.push_back(model);
  frame.push_back(cmd);
  frame.push_back(static_cast<Byte>(payload.size()));
  frame.insert(frame.end(), payload.begin(), payload.end());
  frame.push_back(checksum(payload.size(), payload));
  return frame;
}

std::vector<Frame> FrameParser::feed(ByteSpan chunk) {
  buffer_.insert(buffer_.end(), chunk.begin(), chunk.end());

  std::vector<Frame> frames;
  std::size_t consumed = 0;

  while (consumed < buffer_.size()) {
    const std::size_t start = find_magic(buffer_, consumed);
    if (start == kNoPosition) {
      // Keep only a trailing 'A', which might be the first half of the next
      // frame when the stream is split between reads.
      if (buffer_.back() == kMagicA) {
        consumed = buffer_.size() - 1;
      } else {
        consumed = buffer_.size();
      }
      break;
    }

    // Bytes before the magic are noise; skip them.
    consumed = start;

    if (buffer_.size() - consumed < kMinimumFrameSize) {
      break;
    }

    const std::size_t length = buffer_[consumed + 4];
    const std::size_t total = kMinimumFrameSize + length;
    if (buffer_.size() - consumed < total) {
      break;
    }

    frames.push_back(parse_one(buffer_, consumed, length));
    consumed += total;
  }

  if (consumed > 0) {
    buffer_.erase(buffer_.begin(),
                  buffer_.begin() + static_cast<std::ptrdiff_t>(consumed));
  }
  return frames;
}

void FrameParser::reset() noexcept {
  buffer_.clear();
}

ParseResult parse_stream(ByteSpan buffer) {
  FrameParser parser;
  ParseResult result;
  result.frames = parser.feed(buffer);
  result.remainder = parser.buffered();
  return result;
}

ByteSpan keepalive_bytes() noexcept {
  return ByteSpan(kKeepalive);
}

Frame make_keepalive_frame() {
  Frame frame;
  frame.model = kKeepalive[2];
  frame.cmd = kKeepalive[3];
  frame.raw.assign(kKeepalive.begin(), kKeepalive.end());
  frame.checksum_ok = true;
  return frame;
}

std::string to_hex(ByteSpan bytes) {
  std::string result;
  if (bytes.empty()) {
    return result;
  }
  result.reserve(bytes.size() * 3 - 1);
  for (std::size_t index = 0; index < bytes.size(); ++index) {
    if (index != 0) {
      result.push_back(' ');
    }
    const Byte byte = bytes[index];
    result.push_back(kHexDigits[byte >> 4]);
    result.push_back(kHexDigits[byte & 0x0F]);
  }
  return result;
}

} // namespace xboom
