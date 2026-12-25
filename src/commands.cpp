#include "xboom/commands.hpp"

#include <cstdio>
#include <stdexcept>
#include <utility>

namespace xboom::commands {

namespace {

Byte to_byte(int value, const char* name) {
  if (value < 0 || value > 255) {
    throw std::invalid_argument(std::string(name) + " must be 0..255");
  }
  return static_cast<Byte>(value);
}

std::string hex2(int value) {
  char text[8];
  std::snprintf(text, sizeof(text), "%02x", value & 0xFF);
  return text;
}

Action make(Byte cmd, std::vector<Byte> payload,
            std::optional<Byte> fixed_major, std::string label) {
  Action action;
  action.cmd = cmd;
  action.payload = std::move(payload);
  action.fixed_major = fixed_major;
  action.label = std::move(label);
  return action;
}

std::string beat_label(bool on) {
  return std::string("party beat/flicker ") + (on ? "on" : "off");
}

} // namespace

std::vector<Action> lighting_theme(int theme, int beat) {
  const Byte value = to_byte(theme, "theme");
  std::vector<Action> actions;
  actions.push_back(make(kLightingCmd, {0x00, value}, std::nullopt,
                         "lighting theme " + std::to_string(theme)));
  if (beat >= 0) {
    actions.push_back(make(kLightingCmd, {0x03, static_cast<Byte>(beat ? 1 : 0)},
                           std::nullopt, beat_label(beat != 0)));
  }
  return actions;
}

std::vector<Action> lighting_refresh() {
  std::vector<Action> actions;
  actions.push_back(make(kLightingCmd, {0x02}, std::nullopt,
                         "lighting supported themes"));
  actions.push_back(make(kLightingCmd, {0x05}, std::nullopt,
                         "lighting supported colours"));
  actions.push_back(make(kLightingCmd, {}, std::nullopt,
                         "lighting current theme"));
  actions.push_back(make(kLightingCmd, {0x07}, std::nullopt, "jellybean state"));
  return actions;
}

std::vector<Action> party_beat(bool enabled) {
  std::vector<Action> actions;
  actions.push_back(make(kLightingCmd, {0x03, static_cast<Byte>(enabled ? 1 : 0)},
                         std::nullopt, beat_label(enabled)));
  return actions;
}

std::vector<Action> jellybean(int color, int speed, bool beat) {
  const Byte color_byte = to_byte(color, "colour");
  const Byte speed_byte = to_byte(speed, "speed");
  if (speed_byte > 2) {
    throw std::invalid_argument("jellybean speed must be 0, 1 or 2");
  }
  std::vector<Action> actions;
  actions.push_back(make(kLightingCmd,
                         {0x00, static_cast<Byte>(LightingTheme::Jellybean)},
                         std::nullopt, "lighting theme 26 (jellybean)"));
  actions.push_back(make(kLightingCmd,
                         {0x07, speed_byte, static_cast<Byte>(beat ? 1 : 0),
                          color_byte},
                         std::nullopt, "jellybean colour/speed/beat"));
  return actions;
}

std::vector<Action> eq_preset(int preset) {
  const Byte value = to_byte(preset, "preset");
  std::vector<Action> actions;
  actions.push_back(make(kEqBandsCmd, {0x00, value}, std::nullopt,
                         "EQ preset 0x" + hex2(preset)));
  return actions;
}

std::vector<Action> eq_status() {
  std::vector<Action> actions;
  actions.push_back(make(kEqStatusCmd, {0x00}, std::nullopt, "EQ status query"));
  return actions;
}

std::vector<Action> eq_reset() {
  std::vector<Action> actions;
  actions.push_back(make(kEqResetCmd, {0x02}, std::nullopt, "reset user EQ preset"));
  return actions;
}

std::vector<Action> sleep_timer(int minutes) {
  const Byte value = to_byte(minutes, "minutes");
  std::vector<Action> actions;
  if (value == 0) {
    actions.push_back(make(kSleepTimerCmd, {0x00, 0x00}, kSettingsMajor,
                           "sleep timer off"));
  } else {
    actions.push_back(make(kSleepTimerCmd, {0x01, value}, kSettingsMajor,
                           "sleep timer " + std::to_string(minutes) + " min"));
  }
  return actions;
}

std::vector<Action> settings_toggle(int cmd, bool enabled) {
  const Byte command = to_byte(cmd, "command");
  std::vector<Action> actions;
  actions.push_back(make(command, {static_cast<Byte>(enabled ? 1 : 0)},
                         kSettingsMajor,
                         std::string(enabled ? "enable" : "disable") +
                             " 0x0d/0x" + hex2(cmd)));
  return actions;
}

std::vector<Action> settings_enum(int cmd, int value) {
  const Byte command = to_byte(cmd, "command");
  const Byte byte_value = to_byte(value, "value");
  std::vector<Action> actions;
  actions.push_back(make(command, {byte_value}, kSettingsMajor,
                         "set 0x0d/0x" + hex2(cmd) + " to " +
                             std::to_string(value)));
  return actions;
}

std::vector<Action> settings_number(int cmd, int value) {
  return settings_enum(cmd, value);
}

const std::vector<SettingDef>& settings() {
  using K = SettingKind;
  static const std::vector<SettingDef> table = {
      {0x06, "Beep sound", K::Toggle, "Sound", "Audible key/notification beep.", {}, 0, 1},
      {0x48, "Audio guidance", K::Toggle, "Sound", "Spoken guidance.", {}, 0, 1},
      {0x09, "DRC", K::Toggle, "Sound", "Dynamic range compression.", {}, 0, 1},
      {0x1C, "Auto volume", K::Toggle, "Sound", "Automatic volume levelling.", {}, 0, 1},
      {0x28, "User EQ enable", K::Toggle, "Sound", "Enable the user equalizer preset.", {}, 0, 1},
      {0x2D, "Auto power management", K::Toggle, "Power", "Automatic power management.", {}, 0, 1},
      {0x35, "Auto power on", K::Toggle, "Power", "Automatic power-on.", {}, 0, 1},
      {0x5B, "BT auto power", K::Enum, "Power", "Bluetooth power-on behaviour.",
       {{0, "Off"}, {1, "On while charging"}, {2, "Always"}}, 0, 1},
      {0x19, "TV remote", K::Toggle, "Input / display", "TV remote control support.", {}, 0, 1},
      {0x34, "Headphone gain", K::Toggle, "Input / display", "Headphone gain.", {}, 0, 1},
      {0x37, "UAC 2.0", K::Toggle, "Input / display", "USB Audio Class 2.0 mode.", {}, 0, 1},
      {0x39, "Aux out gain", K::Toggle, "Input / display", "Auxiliary output gain.", {}, 0, 1},
      {0x49, "LED display", K::Enum, "Input / display", "Display on/off behaviour.",
       {{0, "Auto"}, {1, "Off"}, {2, "On"}}, 0, 1},
      {0x1A, "AV sync", K::Number, "Input / display", "A/V sync offset in milliseconds.", {}, 0, 255},
      {0x07, "Toggle 0x07", K::Toggle, "Unresolved", "Getter o6() exists; UI label unresolved.", {}, 0, 1},
      {0x1D, "Toggle 0x1D", K::Toggle, "Unresolved", "Getter j6() exists; UI label unresolved.", {}, 0, 1},
      {0x33, "Toggle 0x33", K::Toggle, "Unresolved", "Getter k7() exists; UI label unresolved.", {}, 0, 1},
      {0x36, "Toggle 0x36", K::Toggle, "Unresolved", "Getter R6() exists; UI label unresolved.", {}, 0, 1},
      {0x4B, "Toggle 0x4B", K::Toggle, "Unresolved", "Getter a7() exists; UI label unresolved.", {}, 0, 1},
  };
  return table;
}

} // namespace xboom::commands
