#include "xboom/atlas.hpp"

#include <algorithm>
#include <array>
#include <cstddef>
#include <iterator>
#include <optional>
#include <string_view>
#include <vector>

namespace xboom {
namespace {

constexpr MajorPolicy kDevice = MajorPolicy::Device;
constexpr MajorPolicy kFixed = MajorPolicy::Fixed;
constexpr Evidence kStatic = Evidence::Static;
constexpr Evidence kObserved = Evidence::Observed;

// The order is deliberate: find_outbound() returns the first match, and the
// app itself has two meanings for cmd 0x46 (folder select vs factory reset).
constexpr CommandInfo kOutbound[] = {
    // ---- transport / volume (device major) --------------------------------
    {0x0A, "play", "", kDevice, 0, "playback",
     "PlaybackService.java:928; e7/r.java:428",
     "display notification for the app's local player; not an A2DP transport "
     "control",
     kStatic},
    {0x0B, "pause", "", kDevice, 0, "playback",
     "PlaybackService.java:821; e7/r.java:445",
     "display notification for the app's local player; not an A2DP transport "
     "control",
     kStatic},
    // 0x0C is intentionally absent: g6.l.D handles it as an inbound stop
    // request from the speaker's button; the app never sends it outbound.
    {0x02, "volume", "[state, level] or [state, level, extra]", kDevice, 0,
     "volume", "PlaybackService.T1/P0; observed 2026-10-24",
     "state byte is learned from inbound 0x02 (PL7: 0x1E); observed volume 15 "
     "= 1e 0f",
     kObserved},
    {0x2E, "channel_volume", "[channel, level+50] or [level+50, channel]",
     kDevice, 0, "volume", "n6/f0.java:538,546 (order is model-dependent)", "",
     kStatic},
    {0x15, "file_list_request",
     "[2, hi, lo] | [3, hi, lo] | [5, ...] | [7, hi, lo, pos_hi, pos_lo]",
     kDevice, 0, "usb browser", "g6/l.X/Y/Z/a0/b0; l1.java:1239,1314",
     "sub-type selects which list/page", kStatic},
    {0x0F, "media_nav_0f", "", kDevice, 0, "usb browser",
     "l7/h3.java:451 (R sender)", "direction semantics unresolved", kStatic},
    {0x10, "media_nav_10", "", kDevice, 0, "usb browser",
     "l7/h3.java:459 (R sender)", "direction semantics unresolved", kStatic},
    {0x11, "media_nav_11", "", kDevice, 0, "usb browser",
     "l7/h3.java:467 (R sender)", "direction semantics unresolved", kStatic},
    {0x12, "media_nav_12", "", kDevice, 0, "usb browser",
     "l7/h3.java:443 (R sender)", "direction semantics unresolved", kStatic},
    {0x46, "folder_select", "[0, index_hi, index_lo]", kDevice, 0,
     "usb browser", "q6/e.java:72; n6/f0.java:2618",
     "same cmd as factory reset; disambiguate by first payload byte", kStatic},
    {0x46, "factory_reset", "[1, 0, 0]", kDevice, 0, "factory reset",
     "m6/b.java:40", "destructive; callers must gate it", kStatic},

    // ---- equalizer --------------------------------------------------------
    {0x1F, "eq_bands",
     "[0, preset] | [1, b0, b1] | [1, b0, b1, b2] | [3, band, level]", kDevice,
     0, "equalizer",
     "i7/f0.java:193-305; i7/s.java:229,378; observed 2026-10-24",
     "[0,preset] SELECTS (reply echoes it; not a read); PL7 IDs: Standard "
     "0x02, SOUND BOOST 0x88, Custom 0x91; use 0x67 for EQ state",
     kObserved},
    {0x5C, "eq_enable_mask", "[0, bitmask]", kDevice, 0, "equalizer",
     "i7/s.java:160; ya/g.java:223", "bit i enables band i", kStatic},
    {0x67, "eq_status_query", "variable", kDevice, 0, "equalizer",
     "i7/g.java:302; observed 2026-10-24",
     "query [00] returns the 38-byte EQ state block", kObserved},
    {0x2B, "dj_pad_toggle", "[pad, 1 << effect] | [pad, 0]", kDevice, 0,
     "dj mode", "n6/r0.java:33-44",
     "was mislabelled as an EQ band command in an earlier draft", kStatic},
    {0x68, "auto_dj", "[1, mode] (0 off, 1 shuffle, 2 sequential)", kDevice, 0,
     "auto-dj", "l7/h3.java:499", "", kStatic},
    {0x6B, "eq_preset_reset", "[2] (Eq.RESET)", kDevice, 0, "equalizer",
     "u7/u.java:347", "", kStatic},
    {0x70, "user_eq", "4-byte edit or 69-byte preset blob", kDevice, 0,
     "equalizer", "oa/z.java:485; ItemUserEqEditPager.java:165", "", kStatic},
    {0x60, "dj_cue", "[subtype, side] (0 move, 1 set; side 0 left, 1 right)",
     kDevice, 0, "dj mode", "n6/f0.java:2662,2672", "", kStatic},
    {0x61, "dj_toggle_61", "[0, 0|1]", kDevice, 0, "dj mode",
     "n6/f0.java:2730,2736", "on/off action, UI label unresolved", kStatic},
    {0x63, "dj_pad_params", "[pad, values...]", kDevice, 0, "dj mode",
     "n6/f0.java:825-858,2694", "", kStatic},
    {0x64, "dj_jog", "[side, (angle>>8)|0x80, angle&0xff]", kDevice, 0,
     "dj mode", "n6/f0.java:376,607,1182,1208", "", kStatic},
    {0x2A, "dj_pad_effect", "[pad, e0, e1, e2, e3]", kDevice, 0, "dj mode",
     "n6/f.java:898; n6/f0.java:2576-2586", "", kStatic},

    // ---- lighting ---------------------------------------------------------
    {0x49, "lighting_theme",
     "[0, theme] | [3, on] | [4, speed, beat, bitmask...] | "
     "[7, speed, beat, colour]",
     kDevice, 0, "lighting",
     "a7/i.java:73; z6/b.java:135; b7/h.java:143-212,356; "
     "b7/l.java:152-227; tabhost/f.java:53,67; observed 2026-10-24/25",
     "theme IDs are 0 and 16..26 (not the 0..4 mood); subtype 3 is the "
     "party/water/forest touch/flicker frame; subtype 4 is My Style; subtype "
     "7 is Jellybean; [7] queries [07, speed, beat, colour]; [02] returns "
     "the supported theme list and [05] the supported colour list",
     kObserved},
    {0x6D, "lighting_color",
     "[mood, 4, set] | [mood, 3, level] | [mood, 1, MY_PICK=3, slot, r, g, b]",
     kDevice, 0, "lighting", "d9/i.java:55-56; u7/u.java:259,272",
     "first byte is the lighting mood (c6.c$e), not a zone", kStatic},
    {0x6E, "party_strobe", "[mood, 1, on]", kDevice, 0, "lighting",
     "l7/h3.java:3206,3961,4056",
     "mood is normally PARTY=3; 0 (OFF) makes the speaker ignore it", kStatic},
    {0x73, "candle_effect", "[mood, 1, on]", kDevice, 0, "lighting",
     "l7/h3.java:3237", "mood is the current lighting mood, not a zone",
     kStatic},
    {0x74, "stage_lighting", "[subtype, value]", kDevice, 0, "lighting",
     "l7/h3.java:2450,2543,2964", "", kStatic},
    {0x75, "dot_animation", "[0, on] | [1, list_subtype, ...] | [4, playing]",
     kDevice, 0, "dot animation",
     "p7/h0.java:87-116; DotAnimationDrawEditPresenter.java:445,487", "",
     kStatic},
    {0x76, "woofer_lighting",
     "[subtype, ...] (7-byte edit form: [1, type, index, r, g, b, on])",
     kDevice, 0, "woofer lighting", "w7/q.java:49-180", "", kStatic},
    {0x71, "ultragear_lighting", "[0, 1, 0, 1, r, g, b] | [0, 3, brightness]",
     kDevice, 0, "ultragear",
     "ab/h.java:59-247; queries [00 00]/[00 05] observed 2026-10-24",
     "no reply observed on the PL7", kObserved},
    {0x7F, "dot_rotate", "[0|1]", kDevice, 0, "dot animation",
     "l7/h3.java:2794", "", kStatic},

    // ---- sound / modes ----------------------------------------------------
    {0x69, "mood", "[subtype, value]", kDevice, 0, "sound mode",
     "d9/i.java:216; l7/h3.java:2249; n8/j.java:107-109", "", kStatic},
    {0x47, "healing_color", "[1, 1, red, green, blue]", kFixed, 0x0D,
     "healing therapy",
     "HealingTherapySettingFragment.java:335-336; a6/r.java, a6/s.java", "",
     kStatic},
    {0x47, "healing_query", "", kDevice, 0, "healing therapy",
     "capture 2026-10-24; reply [00], device-major query form", "", kObserved},
    {0x5A, "one_touch_mode", "[0] | [1, a, b, c, mode]", kFixed, 0x0D,
     "one-touch", "BTControllerService.java:1376-1385 (hardcoded major 13)", "",
     kStatic},
    {0x7C, "one_touch_failure", "[1]", kDevice, 0, "one-touch",
     "BTControllerService.r2", "", kStatic},
    {0x3E, "multi_jukebox",
     "[1, 0] | [3, 1, mode, -1, -1, -1] | [7, on] | [1, 4, n, ...]", kDevice, 0,
     "multi jukebox", "c7/q.java:219-2428", "", kStatic},
    {0x48, "dual_play", "[0, on] | [1, 1]", kDevice, 0, "dual play / twin mode",
     "o6/g.java:159; o6/e.java:47; query observed 2026-10-24",
     "empty payload queries; reply observed [0,1,0,0,3]", kObserved},
    {0x59, "karaoke_vocal", "[0, effect]", kDevice, 0, "karaoke",
     "y6/g.java:66", "", kStatic},
    {0x4E, "karaoke_pitch", "[level]", kDevice, 0, "karaoke",
     "y6/d.java:119,150,506,537", "", kStatic},
    {0x51, "karaoke_voice_cancel", "[0|1]", kDevice, 0, "karaoke",
     "y6/d.java:473", "", kStatic},
    {0x57, "karaoke_mic_volume", "[level]", kDevice, 0, "karaoke",
     "y6/d.java:889 (true branch)", "", kStatic},
    {0x58, "karaoke_echo", "[0|1|2]", kDevice, 0, "karaoke",
     "y6/d.java:400-435", "", kStatic},
    {0x79, "karaoke_guitar_volume", "[level]", kDevice, 0, "karaoke",
     "y6/d.java:889 (false branch)", "", kStatic},
    {0x3A, "preset_clear", "[1, 1]", kDevice, 0, "radio presets",
     "d7/k.java:86", "", kStatic},

    // ---- timing / connection ---------------------------------------------
    {0x14, "sleep_timer", "[1, minutes] | [0, 0]", kFixed, 0x0D, "sleep timer",
     "BTControllerService.B1 (hardcoded major 13)", "", kStatic},
    {0x0D, "disconnect", "[type, flag, mac0..mac5, tail]", kFixed, 0x00,
     "connection", "BTControllerService.a0", "", kStatic},
    {0x14, "app_connect_ack", "[1, mac0..mac5]", kFixed, 0x00, "connection",
     "o2.java:125; l1.java:404", "", kStatic},
    {0x0B, "keepalive", "", kFixed, 0x00, "connection", "k6.a; observed on PL7",
     "", kObserved},
    {0x16, "query", "", kFixed, 0x00, "connection",
     "BTControllerService.java:632; observed on PL7", "", kObserved},
    {0x10, "list_long_10", "[0, model, 0]", kFixed, 0x00, "usb browser",
     "l7/h3.java:414,519",
     "long form of the device-major list request; inferred", kStatic},
    {0x11, "selection_long_11", "4 bytes [0, ...]", kFixed, 0x00, "usb browser",
     "l7/h3.java:480", "long form of the 0x11 navigation command; inferred",
     kStatic},

    // ---- observed in evidence/capture-ui-session-2026-10-24.btsnoop ------
    // Commands are read/write: an empty payload (or a query sub-type) asks
    // for the current state; the reply repeats the same (major, cmd).
    {0x03, "state_query", "", kDevice, 0, "status",
     "capture 2026-10-24; reply is the 17-byte state block", "", kObserved},
    {0x5E, "query_5e", "", kDevice, 0, "status",
     "capture 2026-10-24; reply [00], purpose unresolved", "", kObserved},

    // ---- handshake / capability probes (controller channel) --------------
    {0x04, "probe_04", "", kFixed, 0x00, "handshake",
     "capture 2026-10-24; reply [07 60]", "", kObserved},
    {0x06, "capabilities_long", "", kFixed, 0x00, "handshake",
     "capture 2026-10-24; 101-byte reply", "", kObserved},
    {0x08, "capabilities", "", kFixed, 0x00, "handshake",
     "capture 2026-10-24; 16-byte reply", "", kObserved},
    {0x13, "probe_13", "", kFixed, 0x00, "handshake",
     "capture 2026-10-24; reply [00]", "", kObserved},
    {0x15, "probe_15", "", kFixed, 0x00, "handshake",
     "capture 2026-10-24; no direct reply", "", kObserved},
    {0x17, "probe_17", "[0f]", kFixed, 0x00, "handshake",
     "capture 2026-10-24; reply [00]", "", kObserved},
    {0x19, "probe_19", "", kFixed, 0x00, "handshake",
     "capture 2026-10-24; reply [12]", "", kObserved},
    {0x20, "peer_info", "", kFixed, 0x00, "handshake",
     "capture 2026-10-24; reply is the peer adapter MAC", "", kObserved},
    {0x0D, "probe_0d", "", kFixed, 0x0D, "handshake",
     "capture 2026-10-24; no reply", "", kObserved},

    // ---- device-info channel (major 0x0C) --------------------------------
    {0x00, "info_00", "", kFixed, 0x0C, "device info",
     "capture 2026-10-24; reply [04 a0 00]", "", kObserved},
    {0x01, "device_info", "[page, 0x07]", kFixed, 0x0C, "device info",
     "capture 2026-10-24; 100-byte ASCII reply (P011/HomeAudio/PL7C/MICOM)", "",
     kObserved},

    // ---- settings channel (major 0x0D) -----------------------------------
    {0x06, "beep_sound", "[0|1]", kFixed, 0x0D, "settings",
     "v9/k.java:87-98; query observed 2026-10-24", "", kStatic},
    {0x08, "device_08", "[00 01 00 11 30 32 02]", kFixed, 0x0D, "settings",
     "capture 2026-10-24; reply [00 00 00]",
     "payload looks like a date/time stamp; unresolved", kObserved},
    {0x07, "settings_toggle_07", "[0|1]", kFixed, 0x0D, "settings",
     "s9/y0.java:482", "getter o6(); UI label not resolved", kStatic},
    {0x09, "drc", "[0|1]", kFixed, 0x0D, "settings", "bb/s.java:557", "",
     kStatic},
    {0x19, "tv_remote", "[0|1]", kFixed, 0x0D, "settings", "s9/y0.java:518", "",
     kStatic},
    {0x1A, "av_sync", "[ms]", kFixed, 0x0D, "settings", "s9/y0.java:108-128",
     "", kStatic},
    {0x1C, "auto_volume", "[0|1]", kFixed, 0x0D, "settings", "s9/y0.java:342",
     "", kStatic},
    {0x1D, "settings_toggle_1d", "[0|1]", kFixed, 0x0D, "settings",
     "s9/y0.java:314", "getter j6(); UI label not resolved", kStatic},
    {0x20, "karaoke_query", "", kFixed, 0x0D, "karaoke", "y6/d.java:826", "",
     kStatic},
    {0x28, "user_eq_enable", "[0|1]", kFixed, 0x0D, "equalizer",
     "i7/s.java:219", "", kStatic},
    {0x2D, "auto_power_management", "[0|1]", kFixed, 0x0D, "settings",
     "bb/s.java:545", "", kStatic},
    {0x2E, "channel_volume_query", "", kFixed, 0x0D, "volume",
     "PlaybackService.java:281", "", kStatic},
    {0x33, "settings_toggle_33", "[0|1]", kFixed, 0x0D, "settings",
     "l7/h3.java:4347", "getter k7(); UI label not resolved", kStatic},
    {0x34, "headphone_gain", "[0|1]", kFixed, 0x0D, "settings",
     "l7/h3.java:2364", "", kStatic},
    {0x35, "auto_power_on", "[0|1]", kFixed, 0x0D, "settings", "s9/y0.java:382",
     "", kStatic},
    {0x36, "settings_toggle_36", "[0|1]", kFixed, 0x0D, "settings",
     "l7/h3.java:3568", "getter R6(); UI label not resolved", kStatic},
    {0x37, "uac_2_0", "[0|1]", kFixed, 0x0D, "settings", "l7/h3.java:2558", "",
     kStatic},
    {0x39, "aux_out_gain", "[0|1]", kFixed, 0x0D, "settings", "bb/s.java:178",
     "", kStatic},
    {0x48, "audio_guidance", "[0|1]", kFixed, 0x0D, "settings",
     "v9/k.java:87-98", "", kStatic},
    {0x49, "led_display", "[0 auto|1 off|2 on]", kFixed, 0x0D, "settings",
     "ca/k.java:69-87", "", kStatic},
    {0x4B, "settings_toggle_4b", "[0|1]", kFixed, 0x0D, "settings",
     "s9/y0.java:415", "getter a7(); UI label not resolved", kStatic},
    {0x55, "karaoke_query_55", "", kFixed, 0x0D, "karaoke", "y6/d.java:827", "",
     kStatic},
    {0x5B, "bt_auto_power_on", "[0 off|1 charging|2 always]", kFixed, 0x0D,
     "settings", "aa/k.java:67-79", "", kStatic},
    {0x60, "preset_sequence", "[0|1]", kFixed, 0x0D, "radio presets",
     "l7/h3.java:557", "", kStatic},
    {0x41, "usb_stereo", "[1 stereo|0 surround]", kFixed, 0x0D, "usb input",
     "l7/h3.java:222-230", "", kStatic},

    // ---- USB media channel (major 0x41) ----------------------------------
    {0x0A, "usb_play_track", "[index_hi, index_lo]", kFixed, 0x41,
     "usb browser", "q6/e.java:288; q6/g.java:193", "", kStatic},
    {0x0B, "usb_pause", "", kFixed, 0x41, "usb browser", "n6/f0.java:1498", "",
     kStatic},
    {0x15, "usb_file_list", "[2, hi, lo] | [7, hi, lo, pos_hi, pos_lo]", kFixed,
     0x41, "usb browser", "q6/g.java:53,181", "", kStatic},
    {0x2E, "usb_channel_volume", "[level+50, channel]", kFixed, 0x41,
     "usb browser", "n6/f0.java:3416", "", kStatic},
    {0x5A, "usb_one_touch", "[0]", kFixed, 0x41, "usb browser",
     "n6/f0.java:2212", "", kStatic},

    // ---- firmware ---------------------------------------------------------
    {0x00, "firmware_data",
     "[5, size...] header | [1, 1, 0, chunk] control | [seq, 1, 0]", kFixed,
     0x0E, "firmware", "l1.java:992-1013; p7/h0.java:108",
     "destructive; callers must gate it", kStatic},
    {0x00, "firmware_last_request", "[5, size...] + file size", kFixed, 0x0E,
     "firmware", "l1.java:1011; p7/h0.java:108", "", kStatic},
    {0x02, "cdn_progress_poll", "[0]", kFixed, 0x0C, "firmware",
     "s9/y0.java:152; bb/s.java:96",
     "sent while a CDN download is running; not a device control", kStatic},
};

constexpr InboundInfo kInbound[] = {
    {0x02, "volume/state report", ""},
    {0x03, "device state block", ""},
    {0x0A, "play request (inbound)", ""},
    {0x0B, "pause request (inbound)", ""},
    {0x0C, "stop request (inbound)", ""},
    {0x0D, "disconnect ack", ""},
    {0x14, "app-connect request", ""},
    {0x16, "query reply", ""},
    {0x06, "capability reply", ""},
    {0x08, "capability reply", ""},
    {0x3F, "feature state", ""},
    {0x5F, "feature state", ""},
    {0x1F, "EQ preset/state", ""},
    {0x20, "peer info", ""},
    {0x48, "dual-play state", ""},
    {0x49, "lighting state", ""},
    {0x5E, "status reply (unresolved)", ""},
};

bool matches_major(const CommandInfo& command,
                   std::optional<Byte> fixed_major) noexcept {
  if (fixed_major.has_value()) {
    return command.major_policy == MajorPolicy::Fixed &&
           command.fixed_major == *fixed_major;
  }
  return command.major_policy == MajorPolicy::Device;
}

bool same_feature(std::string_view left, std::string_view right) noexcept {
  return left == right;
}

} // namespace

CommandRange outbound_commands() noexcept {
  return {kOutbound, std::size(kOutbound)};
}

InboundRange inbound_commands() noexcept {
  return {kInbound, std::size(kInbound)};
}

const CommandInfo* find_outbound(Byte cmd,
                                 std::optional<Byte> fixed_major) noexcept {
  for (const CommandInfo& command : kOutbound) {
    if (command.cmd == cmd && matches_major(command, fixed_major)) {
      return &command;
    }
  }
  return nullptr;
}

const CommandInfo* find_outbound_any(Byte cmd) noexcept {
  for (const CommandInfo& command : kOutbound) {
    if (command.cmd == cmd) {
      return &command;
    }
  }
  return nullptr;
}

const InboundInfo* find_inbound(Byte cmd) noexcept {
  for (const InboundInfo& command : kInbound) {
    if (command.cmd == cmd) {
      return &command;
    }
  }
  return nullptr;
}

Byte major_for(const CommandInfo& command, Byte device_major) noexcept {
  return command.major_policy == MajorPolicy::Fixed ? command.fixed_major
                                                    : device_major;
}

Risk risk_of(Byte cmd, ByteSpan payload) noexcept {
  if (cmd == 0x0E) {
    return {true, "firmware file transfer"};
  }
  if (cmd == 0x46) {
    if (payload.size() == 3 && payload[0] == 1 && payload[1] == 0 &&
        payload[2] == 0) {
      return {true, "factory/reset action"};
    }
    return {true, "factory/reset command family (0x46)"};
  }
  return {};
}

std::vector<std::string_view> features() {
  std::vector<std::string_view> result;
  result.reserve(std::size(kOutbound));
  for (const CommandInfo& command : kOutbound) {
    if (!command.feature.empty()) {
      result.push_back(command.feature);
    }
  }
  std::sort(result.begin(), result.end());
  result.erase(std::unique(result.begin(), result.end(),
                           [](std::string_view left, std::string_view right) {
                             return same_feature(left, right);
                           }),
               result.end());
  return result;
}

std::string_view to_string(LightingTheme value) noexcept {
  switch (value) {
  case LightingTheme::Off:
    return "off";
  case LightingTheme::Party:
    return "party";
  case LightingTheme::Firework:
    return "firework";
  case LightingTheme::Space:
    return "space";
  case LightingTheme::Water:
    return "water";
  case LightingTheme::Forest:
    return "forest";
  case LightingTheme::Cityglow:
    return "cityglow";
  case LightingTheme::Rhythm:
    return "rhythm";
  case LightingTheme::MyStyle:
    return "my style";
  case LightingTheme::Jellybean:
    return "jellybean";
  }
  return "unknown";
}

std::string_view to_string(LightingMood value) noexcept {
  switch (value) {
  case LightingMood::Off:
    return "off";
  case LightingMood::Ambient:
    return "ambient";
  case LightingMood::Nature:
    return "nature";
  case LightingMood::Party:
    return "party";
  case LightingMood::NatureBrightness:
    return "nature brightness";
  }
  return "unknown";
}

std::string_view to_string(JellybeanColor value) noexcept {
  switch (value) {
  case JellybeanColor::Watermelon:
    return "watermelon";
  case JellybeanColor::VeryBlue:
    return "very blue";
  case JellybeanColor::SourLemon:
    return "sour lemon";
  case JellybeanColor::Bubblegum:
    return "bubblegum";
  case JellybeanColor::VeryCherry:
    return "very cherry";
  case JellybeanColor::Blended:
    return "blended";
  }
  return "unknown";
}

std::string_view to_string(MyStyleColor value) noexcept {
  switch (value) {
  case MyStyleColor::Red:
    return "red";
  case MyStyleColor::Yellow:
    return "yellow";
  case MyStyleColor::YellowGreen:
    return "yellow-green";
  case MyStyleColor::Green:
    return "green";
  case MyStyleColor::Blue:
    return "blue";
  case MyStyleColor::Purple:
    return "purple";
  case MyStyleColor::RedPurple:
    return "red-purple";
  case MyStyleColor::Random:
    return "random";
  }
  return "unknown";
}

} // namespace xboom
