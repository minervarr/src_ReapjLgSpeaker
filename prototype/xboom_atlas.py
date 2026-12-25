#!/usr/bin/env python3
"""Command atlas for the LG XBOOM SPP protocol.

One entry per command byte the decompiled app actually sends, with the payload
shape, the app feature it serves, and the class/method it was recovered from.
`evidence` is `static` unless the row was also seen in a btsnoop capture or on
hardware; a row is never promoted by resemblance.

Major-byte policy:

- ``"device"``  send with the learned model byte (``k6.a.y1()``). The default
  in this app version is **7** (``k6.a.f15443d``); see PROTOCOL.md.
- ``0x0D``      settings channel: the app hardcodes major 13 for device
  settings (DRC, auto volume, AV sync, LED display, ...). Keep it literal.
- ``0x41``      USB media channel: file lists, track selection, transport.
- ``0x00``      controller channel: keepalive, query, App Connect ack,
  disconnect.
- ``0x0E``      firmware transfer.
- ``0x0C``      firmware/CDN progress poll (not a device control).

Payload values are decoded from the decompiled call sites; sub-type enums live
below. ``payload`` is documentation, not a parser: builders in the CLI must
construct the same bytes and are covered by tests.

Provenance: ``work/jadx/sources`` of the target APK; the DEX-level tests for
`k6.a.da()`/`oa()` are noted in PROTOCOL.md. No value here was guessed from
"looking right".
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from enum import IntEnum

MAJOR_DEVICE = "device"


# ------------------------------------------------------------------ enums

class Mood(IntEnum):
    """c6.c$b: payload sub-type for cmd 0x69."""
    CURRENT_STATUS = 0
    CHANGE_MOOD = 1
    SUPPORTED_MOOD_LIST = 2
    TOGGLE_MOOD = 3
    ERROR = 255


class Color(IntEnum):
    """c6.c$d: payload sub-type for cmd 0x6D (lighting colour/brightness)."""
    CURRENT_STATUS = 0
    CHANGE_COLOR_PICK = 1
    SUPPORTED_COLOR_SET_LIST = 2
    CHANGE_BRIGHTNESS = 3
    CHANGE_COLOR_SET = 4
    SUPPORTED_COLOR_SET_INFO = 5
    ERROR = 255


class Party(IntEnum):
    """c6.c$g: payload sub-type for cmd 0x6E."""
    CURRENT_STATUS = 0
    CHANGE_PARTY_STROBE_FEATURE_STATE = 1
    ERROR = 255


class Candle(IntEnum):
    """c6.c$a: payload sub-type for cmd 0x73."""
    CURRENT_STATUS = 0
    CHANGE_CANDLE_EFFECT_FEATURE_STATE = 1
    ERROR = 255


class Eq(IntEnum):
    """a6.u: payload sub-type for the equalizer commands."""
    CURRENT_STATUS = 0
    CHANGE_SPECIFIC_BAND_LEVEL = 1
    RESET = 2
    NOTIFY_EDIT_MODE = 3
    USER_EQ_PRESET = 4
    ERROR = 255


class EqPresetKind(IntEnum):
    """a6.v: user-EQ preset kinds."""
    DEFAULT = 0
    USER_EQ = 1
    ERROR = 255


class EqChannel(IntEnum):
    """a6.w: which transducer a user-EQ preset applies to."""
    SPEAKER = 0
    HEADPHONE = 1
    ERROR = 255


class AutoDj(IntEnum):
    """a6.q / a6.p: cmd 0x68 sub-type and play mode."""
    CURRENT_STATUS = 0
    CHANGE_AUTO_DJ_STATE = 1
    ERROR = 255


class PlayMode(IntEnum):
    OFF = 0
    SHUFFLE = 1
    SEQUENTIAL = 2
    ERROR = 255


class OnOff(IntEnum):
    OFF = 0
    ON = 1


class Dot(IntEnum):
    """b6.a: cmd 0x75 sub-types."""
    CHANGE_DOT_ANIMATION_STATUS = 0
    DOT_ANIMATION_LIST_INFO = 1
    RESET = 2
    EDIT_MODE = 3
    CHANGE_PLAYBACK_STATUS = 4
    DOT_ANIMATION_DIMENSION_RATIO = 5
    ERROR = 255


class DotList(IntEnum):
    """b6.c: list sub-types used with Dot.DOT_ANIMATION_LIST_INFO."""
    TOTAL_SUPPORTED_LIST_NUMBER = 0
    TOTAL_SUPPORTED_LIST = 1
    TOTAL_FAVORITE_LIST = 2
    ADD_STRING = 3
    FAVORITE_MIN = 4
    ERROR = 255


class Woofer(IntEnum):
    """e6.a: cmd 0x76 sub-types."""
    CHANGE_WOOFER_LIGHTING_STATUS = 0
    EDIT_WOOFER_LIGHTING_MY_PICK_INFO = 1
    SUPPORTED_LIST = 2
    CHANGE_PLAYBACK_STATUS = 3
    RESET = 4
    PARTY_STROBE = 5
    ERROR = 255


class StageLighting(IntEnum):
    """a.EnumC0150a: cmd 0x74 sub-types (stage/custom lighting)."""
    CHANGE_BEAT_LIGHTING = 1
    CHANGE_BRIGHTNESS = 3
    CHANGE_STAGE_LIGHTING_BRIGHTNESS = 4
    CHANGE_COLOR_SET = 5
    CHANGE_COLOR_PICK = 6
    CHANGE_THEME = 7
    ERROR = 255


class LightingMood(IntEnum):
    """c6.c$e: lighting mood.

    This is the first payload byte of the colour (0x6D), party-strobe (0x6E)
    and candle (0x73) commands, and the value of `0x69 [1, mood]`. It is not
    the LED theme selected by `0x49 [0, theme]`.
    """
    OFF = 0
    AMBIENT = 1
    NATURE = 2
    PARTY = 3
    NATURE_BRIGHTNESS = 4


class ColorSet(IntEnum):
    """c6.b$a.c(): colour-set index used by cmd 0x6D `[mood, 4, index]`.

    The app reuses index 0..2 for the ambient/nature/party groups; 3 is the
    user's my-pick slot and 4 is Aurora.
    """
    MORNING = 0
    AFTERNOON = 1
    NIGHT = 2
    MY_PICK = 3
    AURORA = 4
    ERROR = 255


class LightingTheme(IntEnum):
    """a7.i$a: LED theme IDs for cmd 0x49 `[0, theme]`.

    These are the values the app's lighting-theme picker sends. They are
    different from `LightingMood`; sending 1/3/4 here selects no theme.
    """
    OFF = 0
    PARTY = 16
    FIREWORK = 17
    SPACE = 18
    WATER = 19
    FOREST = 20
    CITYGLOW = 21
    RHYTHM = 22
    MY_STYLE = 23
    JELLYBEAN = 26


class MyStyleColor(IntEnum):
    """a6.n.f175k My Style grid positions (bit index in 0x49 subtype 4).

    The app's grid list is red, yellow, yellow-green, green, blue, purple,
    red-purple, random; `b7/l` sends `[4, speed, beat, bitmask...]` and bit N
    enables grid position N. The device IDs are 0..6 and 255, but the bit index
    is the list position (random is position 7).
    """
    RED = 0
    YELLOW = 1
    YELLOW_GREEN = 2
    GREEN = 3
    BLUE = 4
    PURPLE = 5
    RED_PURPLE = 6
    RANDOM = 7


class MyStyleSpeed(IntEnum):
    """b7/l speed buttons: slow=1, moderate=0, fast=2."""
    SLOW = 1
    MODERATE = 0
    FAST = 2


class JellybeanColor(IntEnum):
    """a6.n jellybean colours (device IDs, not bit positions).

    `b7/h` sends `[7, speed, beat, colour]`; the device advertises the
    supported subset with `0x49 [05]` (PL7: 20..25).
    """
    WATERMELON = 20
    VERY_BLUE = 21
    SOUR_LEMON = 22
    BUBBLEGUM = 23
    VERY_CHERRY = 24
    BLENDED = 25


class LightingSpeed(IntEnum):
    """Shared speed byte for the jellybean and My Style editors."""
    SLOW = 1
    MODERATE = 0
    FAST = 2


class LightingScope(IntEnum):
    """c6.c$f: which lighting feature a command addresses."""
    EQ = 0
    LIGHTING = 1
    PARTY_STROBE = 2
    CANDLE_EFFECT = 3


class PresetClear(IntEnum):
    """d7/k: radio preset clear payload."""
    CONFIRMED = 1


# ------------------------------------------------------------------ atlas

@dataclass(frozen=True)
class Command:
    cmd: int
    name: str
    payload: str
    major: str = MAJOR_DEVICE
    feature: str = ""
    source: str = ""
    note: str = ""
    evidence: str = "static"


ATLAS: tuple[Command, ...] = (
    # ---- transport / volume (device major) -------------------------------
    Command(0x0A, "play", "", feature="playback",
            source="PlaybackService.java:928; e7/r.java:428; z.e3",
            note="display notification for the app's local player; not an "
                 "A2DP transport control"),
    Command(0x0B, "pause", "", feature="playback",
            source="PlaybackService.java:821; e7/r.java:445; z.e3",
            note="display notification for the app's local player; not an "
                 "A2DP transport control"),
    # 0x0C is intentionally absent: g6.l.D handles it as an inbound stop
    # request from the speaker's button; the app never sends it outbound.
    Command(0x02, "volume", "[state, level] or [state, level, extra]",
            feature="volume", source="PlaybackService.T1/P0; observed 2026-10-24",
            note="state byte is learned from inbound 0x02 (PL7: 0x1E); "
                 "observed volume 15 = 1e 0f",
            evidence="observed"),
    Command(0x2E, "channel_volume", "[channel, level+50] or [level+50, channel]",
            feature="volume", source="n6/f0.java:538,546 (order is model-dependent)"),
    Command(0x15, "file_list_request",
            "[2, hi, lo] | [3, hi, lo] | [5, ...] | [7, hi, lo, pos_hi, pos_lo]",
            feature="usb browser", source="g6/l.X/Y/Z/a0/b0; l1.java:1239,1314",
            note="sub-type selects which list/page"),
    Command(0x0F, "media_nav_0f", "", feature="usb browser",
            source="l7/h3.java:451 (R sender)", note="direction semantics unresolved"),
    Command(0x10, "media_nav_10", "", feature="usb browser",
            source="l7/h3.java:459 (R sender)", note="direction semantics unresolved"),
    Command(0x11, "media_nav_11", "", feature="usb browser",
            source="l7/h3.java:467 (R sender)", note="direction semantics unresolved"),
    Command(0x12, "media_nav_12", "", feature="usb browser",
            source="l7/h3.java:443 (R sender)", note="direction semantics unresolved"),
    Command(0x46, "folder_select", "[0, index_hi, index_lo]", feature="usb browser",
            source="q6/e.java:72; n6/f0.java:2618",
            note="same cmd as factory reset; disambiguate by first payload byte"),
    Command(0x46, "factory_reset", "[1, 0, 0]", feature="factory reset",
            source="m6/b.java:40", note="destructive; refused by the CLI"),

    # ---- equalizer ------------------------------------------------------
    Command(0x1F, "eq_bands", "[0, preset] | [1, b0, b1] | [1, b0, b1, b2] | "
                              "[3, band, level]", feature="equalizer",
            source="i7/f0.java:193-305; i7/s.java:229,378; observed 2026-10-24",
            note="[0,preset] SELECTS (reply echoes it; not a read); PL7 IDs: "
                 "Standard 0x02, SOUND BOOST 0x88, Custom 0x91; [1,...] sets "
                 "band levels; use 0x67 for EQ state",
            evidence="observed"),
    Command(0x5C, "eq_enable_mask", "[0, bitmask]", feature="equalizer",
            source="i7/s.java:160; ya/g.java:223",
            note="bit i enables band i"),
    Command(0x67, "eq_status_query", "variable", feature="equalizer",
            source="i7/g.java:302; observed 2026-10-24",
            note="query [00] returns the 38-byte EQ state block",
            evidence="observed"),
    Command(0x2B, "dj_pad_toggle", "[pad, 1 << effect] | [pad, 0]",
            feature="dj mode", source="n6/r0.java:33-44",
            note="was mislabelled as an EQ band command in an earlier draft"),
    Command(0x68, "auto_dj", "[1, mode] (0 off, 1 shuffle, 2 sequential)",
            feature="auto-dj", source="l7/h3.java:499"),
    Command(0x6B, "eq_preset_reset", "[2] (Eq.RESET)", feature="equalizer",
            source="u7/u.java:347"),
    Command(0x70, "user_eq", "4-byte edit or 69-byte preset blob",
            feature="equalizer", source="oa/z.java:485; ItemUserEqEditPager.java:165"),
    Command(0x60, "dj_cue", "[subtype, side] (0 move, 1 set; side 0 left, 1 right)",
            feature="dj mode", source="n6/f0.java:2662,2672"),
    Command(0x61, "dj_toggle_61", "[0, 0|1]", feature="dj mode",
            source="n6/f0.java:2730,2736", note="on/off action, UI label unresolved"),
    Command(0x63, "dj_pad_params", "[pad, values...]", feature="dj mode",
            source="n6/f0.java:825-858,2694"),
    Command(0x64, "dj_jog", "[side, (angle>>8)|0x80, angle&0xff]",
            feature="dj mode", source="n6/f0.java:376,607,1182,1208"),
    Command(0x2A, "dj_pad_effect", "[pad, e0, e1, e2, e3]", feature="dj mode",
            source="n6/f.java:898; n6/f0.java:2576-2586"),

    # ---- lighting -------------------------------------------------------
    Command(0x49, "lighting_theme",
            "[0, theme] | [3, on] | [4, speed, beat, bitmask...] | "
            "[7, speed, beat, colour]",
            feature="lighting",
            source="a7/i.java:73; z6/b.java:135; b7/h.java:143-212,356; b7/l.java:152-227; tabhost/f.java:53,67; observed 2026-10-24/25",
            note="theme IDs are 0 and 16..26 (not the 0..4 mood); subtype 3 is the party/water/forest touch/flicker frame the app sends on ACTION_DOWN and [3,0] on release; subtype 4 is My Style: bit N in the bitmask enables a6.n.f175k colour N; subtype 7 is Jellybean with a6.n device colour 20..25 and the beat flag in byte 2; [7] queries and returns [07, speed, beat, colour]; [02] returns the supported theme list and [05] the supported colour list (PL7: themes 0/16/19/20/26, jellybean 20..25); CURRENT_STATUS is [] -> [0, theme]",
            evidence="observed"),
    Command(0x6D, "lighting_color",
            "[mood, 4, set] | [mood, 3, level] | [mood, 1, MY_PICK=3, slot, r, g, b]",
            feature="lighting", source="d9/i.java:55-56; u7/u.java:259,272",
            note="first byte is the lighting mood (c6.c$e), not a zone"),
    Command(0x6E, "party_strobe", "[mood, 1, on]", feature="lighting",
            source="l7/h3.java:3206,3961,4056",
            note="mood is normally PARTY=3; 0 (OFF) makes the speaker ignore it"),
    Command(0x73, "candle_effect", "[mood, 1, on]", feature="lighting",
            source="l7/h3.java:3237",
            note="mood is the current lighting mood, not a zone"),
    Command(0x74, "stage_lighting", "[subtype, value]", feature="lighting",
            source="l7/h3.java:2450,2543,2964"),
    Command(0x75, "dot_animation",
            "[0, on] | [1, list_subtype, ...] | [4, playing]", feature="dot animation",
            source="p7/h0.java:87-116; DotAnimationDrawEditPresenter.java:445,487"),
    Command(0x76, "woofer_lighting",
            "[subtype, ...] (7-byte edit form: [1, type, index, r, g, b, on])",
            feature="woofer lighting", source="w7/q.java:49-180"),
    Command(0x71, "ultragear_lighting",
            "[0, 1, 0, 1, r, g, b] | [0, 3, brightness]", feature="ultragear",
            source="ab/h.java:59-247; queries [00 00]/[00 05] observed 2026-10-24",
            note="no reply observed on the PL7", evidence="observed"),
    Command(0x7F, "dot_rotate", "[0|1]", feature="dot animation",
            source="l7/h3.java:2794"),

    # ---- sound / modes --------------------------------------------------
    Command(0x69, "mood", "[subtype, value]", feature="sound mode",
            source="d9/i.java:216; l7/h3.java:2249; n8/j.java:107-109"),
    Command(0x47, "healing_color", "[1, 1, red, green, blue]",
            major="0x0D", feature="healing therapy",
            source="HealingTherapySettingFragment.java:335-336; a6/r.java, a6/s.java"),
    Command(0x47, "healing_query", "", feature="healing therapy",
            source="capture 2026-10-24; reply [00], device-major query form",
            evidence="observed"),
    Command(0x5A, "one_touch_mode", "[0] | [1, a, b, c, mode]", major="0x0D",
            feature="one-touch",
            source="BTControllerService.java:1376-1385 (hardcoded major 13)"),
    Command(0x7C, "one_touch_failure", "[1]", feature="one-touch",
            source="BTControllerService.r2"),
    Command(0x3E, "multi_jukebox",
            "[1, 0] | [3, 1, mode, -1, -1, -1] | [7, on] | [1, 4, n, ...]",
            feature="multi jukebox", source="c7/q.java:219-2428"),
    Command(0x48, "dual_play", "[0, on] | [1, 1]", feature="dual play / twin mode",
            source="o6/g.java:159; o6/e.java:47; query observed 2026-10-24",
            note="empty payload queries; reply observed [0,1,0,0,3]",
            evidence="observed"),
    Command(0x59, "karaoke_vocal", "[0, effect]", feature="karaoke",
            source="y6/g.java:66"),
    Command(0x4E, "karaoke_pitch", "[level]", feature="karaoke",
            source="y6/d.java:119,150,506,537"),
    Command(0x51, "karaoke_voice_cancel", "[0|1]", feature="karaoke",
            source="y6/d.java:473"),
    Command(0x57, "karaoke_mic_volume", "[level]", feature="karaoke",
            source="y6/d.java:889 (true branch)"),
    Command(0x58, "karaoke_echo", "[0|1|2]", feature="karaoke",
            source="y6/d.java:400-435"),
    Command(0x79, "karaoke_guitar_volume", "[level]", feature="karaoke",
            source="y6/d.java:889 (false branch)"),
    Command(0x3A, "preset_clear", "[1, 1]", feature="radio presets",
            source="d7/k.java:86"),

    # ---- timing / connection -------------------------------------------
    Command(0x14, "sleep_timer", "[1, minutes] | [0, 0]", major="0x0D",
            feature="sleep timer",
            source="BTControllerService.B1 (hardcoded major 13)"),
    Command(0x0D, "disconnect", "[type, flag, mac0..mac5, tail]",
            major="0x00", feature="connection", source="BTControllerService.a0"),
    Command(0x14, "app_connect_ack", "[1, mac0..mac5]", major="0x00",
            feature="connection", source="o2.java:125; l1.java:404"),
    Command(0x0B, "keepalive", "", major="0x00", feature="connection",
            source="k6.a; observed on PL7", evidence="observed"),
    Command(0x16, "query", "", major="0x00", feature="connection",
            source="BTControllerService.java:632; observed on PL7",
            evidence="observed"),
    Command(0x10, "list_long_10", "[0, model, 0]", major="0x00",
            feature="usb browser", source="l7/h3.java:414,519",
            note="long form of the device-major list request; inferred"),
    Command(0x11, "selection_long_11", "4 bytes [0, ...]", major="0x00",
            feature="usb browser", source="l7/h3.java:480",
            note="long form of the 0x11 navigation command; inferred"),

    # ---- observed in evidence/capture-ui-session-2026-10-24.btsnoop ----
    # Commands are read/write: an empty payload (or a query sub-type) asks for
    # the current state, and the reply repeats the same (major, cmd).
    Command(0x03, "state_query", "", feature="status",
            source="capture 2026-10-24; reply is the 17-byte state block",
            evidence="observed"),
    Command(0x5E, "query_5e", "", feature="status",
            source="capture 2026-10-24; reply [00], purpose unresolved",
            evidence="observed"),

    # ---- handshake / capability probes (controller channel) -------------
    Command(0x04, "probe_04", "", major="0x00", feature="handshake",
            source="capture 2026-10-24; reply [07 60]", evidence="observed"),
    Command(0x06, "capabilities_long", "", major="0x00", feature="handshake",
            source="capture 2026-10-24; 101-byte reply", evidence="observed"),
    Command(0x08, "capabilities", "", major="0x00", feature="handshake",
            source="capture 2026-10-24; 16-byte reply", evidence="observed"),
    Command(0x13, "probe_13", "", major="0x00", feature="handshake",
            source="capture 2026-10-24; reply [00]", evidence="observed"),
    Command(0x15, "probe_15", "", major="0x00", feature="handshake",
            source="capture 2026-10-24; no direct reply", evidence="observed"),
    Command(0x17, "probe_17", "[0f]", major="0x00", feature="handshake",
            source="capture 2026-10-24; reply [00]", evidence="observed"),
    Command(0x19, "probe_19", "", major="0x00", feature="handshake",
            source="capture 2026-10-24; reply [12]", evidence="observed"),
    Command(0x20, "peer_info", "", major="0x00", feature="handshake",
            source="capture 2026-10-24; reply is the peer adapter MAC",
            evidence="observed"),
    Command(0x0D, "probe_0d", "", major="0x0D", feature="handshake",
            source="capture 2026-10-24; no reply", evidence="observed"),

    # ---- device-info channel (major 0x0C) ------------------------------
    Command(0x00, "info_00", "", major="0x0C", feature="device info",
            source="capture 2026-10-24; reply [04 a0 00]", evidence="observed"),
    Command(0x01, "device_info", "[page, 0x07]", major="0x0C",
            feature="device info",
            source="capture 2026-10-24; 100-byte ASCII reply (P011/HomeAudio/PL7C/MICOM)",
            evidence="observed"),

    # ---- settings channel (major 0x0D) ---------------------------------
    Command(0x06, "beep_sound", "[0|1]", major="0x0D", feature="settings",
            source="v9/k.java:87-98; query observed 2026-10-24"),
    Command(0x08, "device_08", "[00 01 00 11 30 32 02]", major="0x0D",
            feature="settings", source="capture 2026-10-24; reply [00 00 00]",
            note="payload looks like a date/time stamp; unresolved",
            evidence="observed"),
    Command(0x07, "settings_toggle_07", "[0|1]", major="0x0D",
            feature="settings", source="s9/y0.java:482",
            note="getter o6(); UI label not resolved"),
    Command(0x09, "drc", "[0|1]", major="0x0D", feature="settings",
            source="bb/s.java:557"),
    Command(0x19, "tv_remote", "[0|1]", major="0x0D", feature="settings",
            source="s9/y0.java:518"),
    Command(0x1A, "av_sync", "[ms]", major="0x0D", feature="settings",
            source="s9/y0.java:108-128"),
    Command(0x1C, "auto_volume", "[0|1]", major="0x0D", feature="settings",
            source="s9/y0.java:342"),
    Command(0x1D, "settings_toggle_1d", "[0|1]", major="0x0D",
            feature="settings", source="s9/y0.java:314",
            note="getter j6(); UI label not resolved"),
    Command(0x20, "karaoke_query", "", major="0x0D", feature="karaoke",
            source="y6/d.java:826"),
    Command(0x28, "user_eq_enable", "[0|1]", major="0x0D", feature="equalizer",
            source="i7/s.java:219"),
    Command(0x2D, "auto_power_management", "[0|1]", major="0x0D",
            feature="settings", source="bb/s.java:545"),
    Command(0x2E, "channel_volume_query", "", major="0x0D", feature="volume",
            source="PlaybackService.java:281"),
    Command(0x33, "settings_toggle_33", "[0|1]", major="0x0D",
            feature="settings", source="l7/h3.java:4347",
            note="getter k7(); UI label not resolved"),
    Command(0x34, "headphone_gain", "[0|1]", major="0x0D", feature="settings",
            source="l7/h3.java:2364"),
    Command(0x35, "auto_power_on", "[0|1]", major="0x0D", feature="settings",
            source="s9/y0.java:382"),
    Command(0x36, "settings_toggle_36", "[0|1]", major="0x0D",
            feature="settings", source="l7/h3.java:3568",
            note="getter R6(); UI label not resolved"),
    Command(0x37, "uac_2_0", "[0|1]", major="0x0D", feature="settings",
            source="l7/h3.java:2558"),
    Command(0x39, "aux_out_gain", "[0|1]", major="0x0D", feature="settings",
            source="bb/s.java:178"),
    Command(0x48, "audio_guidance", "[0|1]", major="0x0D", feature="settings",
            source="v9/k.java:87-98"),
    Command(0x49, "led_display", "[0 auto|1 off|2 on]", major="0x0D",
            feature="settings", source="ca/k.java:69-87"),
    Command(0x4B, "settings_toggle_4b", "[0|1]", major="0x0D",
            feature="settings", source="s9/y0.java:415",
            note="getter a7(); UI label not resolved"),
    Command(0x55, "karaoke_query_55", "", major="0x0D", feature="karaoke",
            source="y6/d.java:827"),
    Command(0x5B, "bt_auto_power_on", "[0 off|1 charging|2 always]", major="0x0D",
            feature="settings", source="aa/k.java:67-79"),
    Command(0x60, "preset_sequence", "[0|1]", major="0x0D", feature="radio presets",
            source="l7/h3.java:557"),
    Command(0x41, "usb_stereo", "[1 stereo|0 surround]", major="0x0D",
            feature="usb input", source="l7/h3.java:222-230"),

    # ---- USB media channel (major 0x41) --------------------------------
    Command(0x0A, "usb_play_track", "[index_hi, index_lo]", major="0x41",
            feature="usb browser", source="q6/e.java:288; q6/g.java:193"),
    Command(0x0B, "usb_pause", "", major="0x41", feature="usb browser",
            source="n6/f0.java:1498"),
    Command(0x15, "usb_file_list", "[2, hi, lo] | [7, hi, lo, pos_hi, pos_lo]",
            major="0x41", feature="usb browser", source="q6/g.java:53,181"),
    Command(0x2E, "usb_channel_volume", "[level+50, channel]", major="0x41",
            feature="usb browser", source="n6/f0.java:3416"),
    Command(0x5A, "usb_one_touch", "[0]", major="0x41", feature="usb browser",
            source="n6/f0.java:2212"),

    # ---- firmware -------------------------------------------------------
    Command(0x00, "firmware_data",
            "[5, size...] header | [1, 1, 0, chunk] control | [seq, 1, 0]",
            major="0x0E", feature="firmware", source="l1.java:992-1013; p7/h0.java:108",
            note="destructive; guarded by the CLI"),
    Command(0x00, "firmware_last_request",
            "[5, size...] + file size", major="0x0E", feature="firmware",
            source="l1.java:1011; p7/h0.java:108"),
    Command(0x02, "cdn_progress_poll", "[0]", major="0x0C", feature="firmware",
            source="s9/y0.java:152; bb/s.java:96",
            note="sent while a CDN download is running; not a device control"),
)


# ------------------------------------------------------------------ helpers

def entries(cmd: int | None = None, major: str | None = None,
            feature: str | None = None) -> list[Command]:
    """Filter the atlas; no argument returns every entry."""
    found = list(ATLAS)
    if cmd is not None:
        found = [entry for entry in found if entry.cmd == cmd]
    if major is not None:
        found = [entry for entry in found if entry.major == major]
    if feature is not None:
        found = [entry for entry in found if entry.feature == feature]
    return found


def label(cmd: int, major: str = MAJOR_DEVICE) -> str:
    """Short human label for a frame's (major policy, cmd), or a placeholder."""
    matches = entries(cmd=cmd, major=major)
    if matches:
        return matches[0].name
    matches = entries(cmd=cmd)
    if len(matches) == 1:
        return matches[0].name
    return f"unknown 0x{cmd:02x}"


def features() -> list[str]:
    return sorted({entry.feature for entry in ATLAS if entry.feature})


def dump() -> dict:
    """Machine-readable snapshot for diffs and the capture atlas comparison."""
    return {
        "source": "com.lge.media.lgxboom 1.12.41, work/jadx/sources",
        "device_major_note": "device = k6.a.y1(), default 7; see PROTOCOL.md",
        "commands": [{
            "cmd": entry.cmd,
            "name": entry.name,
            "payload": entry.payload,
            "major": entry.major,
            "feature": entry.feature,
            "source": entry.source,
            "note": entry.note,
            "evidence": entry.evidence,
        } for entry in ATLAS],
    }


if __name__ == "__main__":
    print(json.dumps(dump(), indent=2))
