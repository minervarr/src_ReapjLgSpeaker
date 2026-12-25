#ifndef XBOOM_DEVICES_HPP
#define XBOOM_DEVICES_HPP

// Which Bluetooth devices look like the speaker, and how to rank candidates.
// Pure rules over a plain record: each platform (BlueZ, Android bonded
// devices, Windows) fills a DeviceInfo from its own stack and reuses them.
//
// The name filter mirrors the original Android app, which only offers
// bonded/discovered devices whose name starts with "LG ", "LG-", "A501" or
// "xboom" (compared case-insensitively).

#include <string>
#include <string_view>

namespace xboom::devices {

struct DeviceInfo {
  std::string name;
  std::string alias;
  std::string icon;
  bool paired = false;
  bool trusted = false;
  bool connected = false;
  bool has_spp = false;
};

// alias, else name, else "(no name)".
std::string label(const DeviceInfo& device);

// True when `text` starts with one of the target prefixes.
bool is_target_name(std::string_view text) noexcept;

bool is_target(const DeviceInfo& device);
// Wider test used to highlight likely speakers in lists.
bool is_lg(const DeviceInfo& device);

// Lower is better (0..8).
int tier(const DeviceInfo& device);
// Higher is better; breaks ties inside a tier.
int score(const DeviceInfo& device);

} // namespace xboom::devices

#endif
