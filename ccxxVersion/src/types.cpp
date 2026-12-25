#include "xboom/types.hpp"

#include <array>
#include <cstddef>
#include <optional>
#include <string>
#include <string_view>

namespace xboom {
namespace {

constexpr char kHexDigits[] = "0123456789ABCDEF";

int hex_value(char c) noexcept {
  if (c >= '0' && c <= '9') {
    return c - '0';
  }
  if (c >= 'a' && c <= 'f') {
    return c - 'a' + 10;
  }
  if (c >= 'A' && c <= 'F') {
    return c - 'A' + 10;
  }
  return -1;
}

std::string_view trim(std::string_view text) noexcept {
  const auto first = text.find_first_not_of(" \t\r\n");
  if (first == std::string_view::npos) {
    return {};
  }
  const auto last = text.find_last_not_of(" \t\r\n");
  return text.substr(first, last - first + 1);
}

} // namespace

std::optional<BluetoothAddress> BluetoothAddress::parse(std::string_view text) {
  text = trim(text);
  if (text.size() != 17) {
    return std::nullopt;
  }

  std::array<Byte, 6> bytes{};
  for (std::size_t index = 0; index < bytes.size(); ++index) {
    const std::size_t position = index * 3;
    if (index > 0) {
      const char separator = text[position - 1];
      if (separator != ':' && separator != '-') {
        return std::nullopt;
      }
    }
    const int high = hex_value(text[position]);
    const int low = hex_value(text[position + 1]);
    if (high < 0 || low < 0) {
      return std::nullopt;
    }
    bytes[index] = static_cast<Byte>((high << 4) | low);
  }
  return BluetoothAddress(bytes);
}

BluetoothAddress
BluetoothAddress::from_bytes(const std::array<Byte, 6>& bytes) {
  return BluetoothAddress(bytes);
}

std::string BluetoothAddress::to_string() const {
  std::string result;
  result.reserve(17);
  for (std::size_t index = 0; index < bytes_.size(); ++index) {
    if (index != 0) {
      result.push_back(':');
    }
    result.push_back(kHexDigits[bytes_[index] >> 4]);
    result.push_back(kHexDigits[bytes_[index] & 0x0F]);
  }
  return result;
}

} // namespace xboom
