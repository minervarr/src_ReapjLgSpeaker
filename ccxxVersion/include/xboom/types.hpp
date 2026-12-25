#pragma once

// Small value types shared by the whole library.
//
// The core is C++17, so it cannot use std::span. ByteSpan and MutableByteSpan
// are deliberately tiny, non-owning views. They never outlive the container
// they were created from.

#include <array>
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

namespace xboom {

using Byte = std::uint8_t;

// The session state machine takes its time as an argument. Keeping the clock
// alias in one place makes it obvious where time enters the core.
using Clock = std::chrono::steady_clock;

class ByteSpan {
public:
  constexpr ByteSpan() noexcept = default;
  constexpr ByteSpan(const Byte* data, std::size_t size) noexcept
      : data_(data), size_(size) {}

  ByteSpan(const std::vector<Byte>& bytes) noexcept
      : data_(bytes.data()), size_(bytes.size()) {}

  template <std::size_t N>
  constexpr ByteSpan(const std::array<Byte, N>& bytes) noexcept
      : data_(bytes.data()), size_(N) {}

  constexpr const Byte* data() const noexcept {
    return data_;
  }
  constexpr std::size_t size() const noexcept {
    return size_;
  }
  constexpr bool empty() const noexcept {
    return size_ == 0;
  }
  constexpr const Byte* begin() const noexcept {
    return data_;
  }
  constexpr const Byte* end() const noexcept {
    return data_ + size_;
  }
  constexpr Byte operator[](std::size_t index) const noexcept {
    return data_[index];
  }

private:
  const Byte* data_ = nullptr;
  std::size_t size_ = 0;
};

class MutableByteSpan {
public:
  constexpr MutableByteSpan() noexcept = default;
  constexpr MutableByteSpan(Byte* data, std::size_t size) noexcept
      : data_(data), size_(size) {}

  MutableByteSpan(std::vector<Byte>& bytes) noexcept
      : data_(bytes.data()), size_(bytes.size()) {}

  template <std::size_t N>
  constexpr MutableByteSpan(std::array<Byte, N>& bytes) noexcept
      : data_(bytes.data()), size_(N) {}

  constexpr Byte* data() const noexcept {
    return data_;
  }
  constexpr std::size_t size() const noexcept {
    return size_;
  }
  constexpr bool empty() const noexcept {
    return size_ == 0;
  }
  constexpr Byte* begin() const noexcept {
    return data_;
  }
  constexpr Byte* end() const noexcept {
    return data_ + size_;
  }
  constexpr Byte& operator[](std::size_t index) const noexcept {
    return data_[index];
  }

private:
  Byte* data_ = nullptr;
  std::size_t size_ = 0;
};

// A classic Bluetooth address in human order: AA:BB:CC:DD:EE:FF.
// The class intentionally knows nothing about BlueZ; platform code converts
// bytes() to its own address type.
class BluetoothAddress {
public:
  BluetoothAddress() = default;

  static std::optional<BluetoothAddress> parse(std::string_view text);
  static BluetoothAddress from_bytes(const std::array<Byte, 6>& bytes);

  const std::array<Byte, 6>& bytes() const noexcept {
    return bytes_;
  }
  std::string to_string() const;

  bool operator==(const BluetoothAddress& other) const noexcept {
    return bytes_ == other.bytes_;
  }
  bool operator!=(const BluetoothAddress& other) const noexcept {
    return !(*this == other);
  }

private:
  explicit BluetoothAddress(const std::array<Byte, 6>& bytes) : bytes_(bytes) {}

  std::array<Byte, 6> bytes_{};
};

} // namespace xboom
