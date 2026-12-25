#pragma once

// Command atlas for the LG XBOOM SPP protocol.
//
// The atlas is data, not behavior. It records every outbound (major, cmd)
// the official app sends, the payload shape, the channel policy and the
// evidence level. The session and platform layers use it for labels and
// safety metadata; they do not keep a second command table.
//
// Evidence levels:
//   Static   - reconstructed from the decompiled app (call site in `source`)
//   Observed - also seen in a btsnoop capture or on the LG-PL7 speaker
//
// A row is never promoted to Observed because its payload "looks right".

#include "xboom/types.hpp"

#include <cstddef>
#include <optional>
#include <string_view>
#include <vector>

namespace xboom {

enum class MajorPolicy : Byte {
  Device, // send with the learned device major (k6.a.y1(), default 7)
  Fixed,  // send with `fixed_major` regardless of the learned model
};

enum class Evidence : Byte {
  Static,
  Observed,
};

enum class Direction : Byte {
  Outbound,
  Inbound,
};

struct CommandInfo {
  Byte cmd = 0;
  std::string_view name;
  std::string_view payload;
  MajorPolicy major_policy = MajorPolicy::Device;
  Byte fixed_major = 0;
  std::string_view feature;
  std::string_view source;
  std::string_view note;
  Evidence evidence = Evidence::Static;
};

struct InboundInfo {
  Byte cmd = 0;
  std::string_view name;
  std::string_view note;
};

struct CommandRange {
  const CommandInfo* data = nullptr;
  std::size_t count = 0;

  const CommandInfo* begin() const noexcept {
    return data;
  }
  const CommandInfo* end() const noexcept {
    return data + count;
  }
  std::size_t size() const noexcept {
    return count;
  }
  bool empty() const noexcept {
    return count == 0;
  }
};

struct InboundRange {
  const InboundInfo* data = nullptr;
  std::size_t count = 0;

  const InboundInfo* begin() const noexcept {
    return data;
  }
  const InboundInfo* end() const noexcept {
    return data + count;
  }
  std::size_t size() const noexcept {
    return count;
  }
  bool empty() const noexcept {
    return count == 0;
  }
};

// All outbound rows, in the order they were recovered.
CommandRange outbound_commands() noexcept;

// All inbound labels. Inbound command bytes are a different namespace:
// an inbound 0x0B is a keepalive reply (or a pause request), not "pause".
InboundRange inbound_commands() noexcept;

// Looks up a row by cmd and channel policy.
//
//   find_outbound(cmd, std::nullopt)    -> device-major row
//   find_outbound(cmd, 0x0D)            -> fixed-major row
//
// Returns nullptr when no row matches.
const CommandInfo* find_outbound(Byte cmd,
                                 std::optional<Byte> fixed_major) noexcept;

// First row for a command regardless of channel. Useful for labels only.
const CommandInfo* find_outbound_any(Byte cmd) noexcept;

const InboundInfo* find_inbound(Byte cmd) noexcept;

// The major byte a command should be sent with.
Byte major_for(const CommandInfo& command, Byte device_major) noexcept;

// Safe handling metadata. 0x0E (firmware) and 0x46 (factory/reset action) are
// always risky. A 0x46 with payload [1, 0, 0] is the destructive dialog action.
struct Risk {
  bool risky = false;
  std::string_view reason;
};

Risk risk_of(Byte cmd, ByteSpan payload) noexcept;

// Sorted, unique feature names present in the atlas.
std::vector<std::string_view> features();

// Payload sub-type enums recovered from the APK. Values are wire values.
enum class Mood : Byte {
  CurrentStatus = 0,
  ChangeMood = 1,
  SupportedMoodList = 2,
  ToggleMood = 3,
  Error = 255,
};

enum class Color : Byte {
  CurrentStatus = 0,
  ChangeColorPick = 1,
  SupportedColorSetList = 2,
  ChangeBrightness = 3,
  ChangeColorSet = 4,
  SupportedColorSetInfo = 5,
  Error = 255,
};

enum class Party : Byte {
  CurrentStatus = 0,
  ChangePartyStrobeFeatureState = 1,
  Error = 255,
};

enum class Candle : Byte {
  CurrentStatus = 0,
  ChangeCandleEffectFeatureState = 1,
  Error = 255,
};

enum class Eq : Byte {
  CurrentStatus = 0,
  ChangeSpecificBandLevel = 1,
  Reset = 2,
  NotifyEditMode = 3,
  UserEqPreset = 4,
  Error = 255,
};

enum class EqPresetKind : Byte {
  Default = 0,
  UserEq = 1,
  Error = 255,
};

enum class EqChannel : Byte {
  Speaker = 0,
  Headphone = 1,
  Error = 255,
};

enum class AutoDj : Byte {
  CurrentStatus = 0,
  ChangeAutoDjState = 1,
  Error = 255,
};

enum class PlayMode : Byte {
  Off = 0,
  Shuffle = 1,
  Sequential = 2,
  Error = 255,
};

enum class OnOff : Byte {
  Off = 0,
  On = 1,
};

enum class Dot : Byte {
  ChangeDotAnimationStatus = 0,
  DotAnimationListInfo = 1,
  Reset = 2,
  EditMode = 3,
  ChangePlaybackStatus = 4,
  DotAnimationDimensionRatio = 5,
  Error = 255,
};

enum class DotList : Byte {
  TotalSupportedListNumber = 0,
  TotalSupportedList = 1,
  TotalFavoriteList = 2,
  AddString = 3,
  FavoriteMin = 4,
  Error = 255,
};

enum class Woofer : Byte {
  ChangeWooferLightingStatus = 0,
  EditWooferLightingMyPickInfo = 1,
  SupportedList = 2,
  ChangePlaybackStatus = 3,
  Reset = 4,
  PartyStrobe = 5,
  Error = 255,
};

enum class StageLighting : Byte {
  ChangeBeatLighting = 1,
  ChangeBrightness = 3,
  ChangeStageLightingBrightness = 4,
  ChangeColorSet = 5,
  ChangeColorPick = 6,
  ChangeTheme = 7,
  Error = 255,
};

// c6.c$e: the first payload byte of 0x6D/0x6E/0x73 and the value of
// 0x69 [1, mood]. This is not the LED theme selected by 0x49 [0, theme].
enum class LightingMood : Byte {
  Off = 0,
  Ambient = 1,
  Nature = 2,
  Party = 3,
  NatureBrightness = 4,
};

enum class ColorSet : Byte {
  Morning = 0,
  Afternoon = 1,
  Night = 2,
  MyPick = 3,
  Aurora = 4,
  Error = 255,
};

// a7.i$a: LED theme IDs for 0x49 [0, theme]. Sending a LightingMood value
// here selects no theme.
enum class LightingTheme : Byte {
  Off = 0,
  Party = 16,
  Firework = 17,
  Space = 18,
  Water = 19,
  Forest = 20,
  Cityglow = 21,
  Rhythm = 22,
  MyStyle = 23,
  Jellybean = 26,
};

// a6.n.f175k My Style grid. The bit index in 0x49 subtype 4 is the list
// position, so Random is bit 7 (the device ID 255 is a separate wire value
// used by the app's colour editor).
enum class MyStyleColor : Byte {
  Red = 0,
  Yellow = 1,
  YellowGreen = 2,
  Green = 3,
  Blue = 4,
  Purple = 5,
  RedPurple = 6,
  Random = 7,
};

enum class MyStyleSpeed : Byte {
  Slow = 1,
  Moderate = 0,
  Fast = 2,
};

// a6.n jellybean colours. These are device IDs, not bit positions.
enum class JellybeanColor : Byte {
  Watermelon = 20,
  VeryBlue = 21,
  SourLemon = 22,
  Bubblegum = 23,
  VeryCherry = 24,
  Blended = 25,
};

enum class LightingSpeed : Byte {
  Slow = 1,
  Moderate = 0,
  Fast = 2,
};

enum class LightingScope : Byte {
  Eq = 0,
  Lighting = 1,
  PartyStrobe = 2,
  CandleEffect = 3,
};

enum class PresetClear : Byte {
  Confirmed = 1,
};

// Human-readable names for the enums used in payloads. The returned views
// point at static storage. Unknown values return "unknown".
std::string_view to_string(LightingTheme value) noexcept;
std::string_view to_string(LightingMood value) noexcept;
std::string_view to_string(JellybeanColor value) noexcept;
std::string_view to_string(MyStyleColor value) noexcept;

} // namespace xboom
