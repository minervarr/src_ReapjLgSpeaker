#include "xboom/devices.hpp"

#include <algorithm>
#include <array>
#include <cctype>

namespace xboom::devices {

namespace {

constexpr std::array<std::string_view, 4> kTargetPrefixes = {"LG ", "LG-",
                                                             "A501", "xboom"};

std::string lower(std::string_view text) {
  std::string out(text);
  std::transform(out.begin(), out.end(), out.begin(), [](unsigned char c) {
    return static_cast<char>(std::tolower(c));
  });
  return out;
}

bool starts_with(const std::string& text, std::string_view prefix) {
  return text.size() >= prefix.size() &&
         text.compare(0, prefix.size(), prefix) == 0;
}

} // namespace

std::string label(const DeviceInfo& device) {
  if (!device.alias.empty()) {
    return device.alias;
  }
  if (!device.name.empty()) {
    return device.name;
  }
  return "(no name)";
}

bool is_target_name(std::string_view text) noexcept {
  const std::string folded = lower(text);
  for (std::string_view prefix : kTargetPrefixes) {
    if (starts_with(folded, lower(prefix))) {
      return true;
    }
  }
  return false;
}

bool is_target(const DeviceInfo& device) {
  return is_target_name(label(device));
}

bool is_lg(const DeviceInfo& device) {
  const std::string text = lower(device.name + " " + device.alias);
  return is_target(device) || text.find("xboom") != std::string::npos ||
         text.find("lg-") != std::string::npos || starts_with(text, "lg ");
}

int tier(const DeviceInfo& device) {
  const bool target = is_target(device);
  const bool audio = device.icon == "audio-card";
  if (device.connected && device.has_spp && target) return 0;
  if (device.connected && device.has_spp) return 1;
  if (device.paired && device.has_spp && target) return 2;
  if (device.paired && device.has_spp) return 3;
  if (device.connected && audio) return 4;
  if (device.paired && audio) return 5;
  if (device.paired) return 6;
  if (target) return 7;
  return 8;
}

int score(const DeviceInfo& device) {
  int points = 0;
  points += device.connected ? 100 : 0;
  points += device.has_spp ? 40 : 0;
  points += is_target(device) ? 30 : 0;
  points += device.paired ? 10 : 0;
  points += device.trusted ? 5 : 0;
  points += device.icon == "audio-card" ? 5 : 0;
  return points;
}

} // namespace xboom::devices
