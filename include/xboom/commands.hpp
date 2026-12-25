#ifndef XBOOM_COMMANDS_HPP
#define XBOOM_COMMANDS_HPP

// Device-changing payload builders for the controls a front end exposes
// (lighting, equalizer, sleep timer, settings channel). The atlas stays the
// single command table; this module only assembles payloads. Every function
// validates its arguments and throws std::invalid_argument when a value does
// not fit one byte. Nothing here touches the link: the caller sends the actions
// with the learned major (fixed_major empty) or the fixed settings major.

#include "xboom/atlas.hpp"
#include "xboom/types.hpp"

#include <cstddef>
#include <optional>
#include <string>
#include <vector>

namespace xboom::commands {

inline constexpr Byte kSettingsMajor = 0x0D;
inline constexpr Byte kLightingCmd = 0x49;
inline constexpr Byte kEqBandsCmd = 0x1F;
inline constexpr Byte kEqStatusCmd = 0x67;
inline constexpr Byte kEqResetCmd = 0x6B;
inline constexpr Byte kSleepTimerCmd = 0x14;

enum class JellybeanSpeed : Byte { Moderate = 0, Slow = 1, Fast = 2 };
enum class LedDisplay : Byte { Auto = 0, Off = 1, On = 2 };
enum class BtAutoPower : Byte { Off = 0, Charging = 1, Always = 2 };
enum class EqPreset : Byte { Standard = 0x02, SoundBoost = 0x88, Custom = 0x91 };

struct Action {
  Byte cmd = 0;
  std::vector<Byte> payload;
  std::optional<Byte> fixed_major; // empty: use the learned device major
  std::string label;
};

// `beat < 0` sends only the theme; 0/1 appends the party beat/flicker frame.
std::vector<Action> lighting_theme(int theme, int beat = -1);
std::vector<Action> lighting_refresh();
std::vector<Action> party_beat(bool enabled);
std::vector<Action> jellybean(int color, int speed = 0, bool beat = false);
std::vector<Action> eq_preset(int preset);
std::vector<Action> eq_status();
std::vector<Action> eq_reset();
// 0 minutes turns the timer off.
std::vector<Action> sleep_timer(int minutes);
std::vector<Action> settings_toggle(int cmd, bool enabled);
std::vector<Action> settings_enum(int cmd, int value);
std::vector<Action> settings_number(int cmd, int value);

enum class SettingKind : Byte { Toggle = 0, Enum = 1, Number = 2 };

struct SettingOption {
  int value = 0;
  std::string_view label;
};

struct SettingDef {
  Byte cmd = 0;
  std::string_view name;
  SettingKind kind = SettingKind::Toggle;
  std::string_view group;
  std::string_view description;
  std::vector<SettingOption> options;
  int minimum = 0;
  int maximum = 1;
};

// Rows of the settings channel (major 0x0D). Only 0x06 and 0x2D were written
// on hardware; the rest are static reconstructions. An unresolved UI label
// stays unresolved rather than being guessed.
const std::vector<SettingDef>& settings();

} // namespace xboom::commands

#endif
