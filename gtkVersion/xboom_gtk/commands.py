"""Device-changing payloads, ported from the frozen prototype builders.

The C++ atlas remains the single command table. This module only assembles
payloads for the controls the UI exposes; every function is covered by an
exact-byte test (tests/test_commands.py) with the prototype call site noted in
the docstring.

All device-major actions leave `fixed_major` as None. Settings/display/sleep
frames use the fixed 0x0D channel, matching the prototype and atlas.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum

SETTINGS_MAJOR = 0x0D
LIGHTING_CMD = 0x49
EQ_BANDS_CMD = 0x1F
EQ_STATUS_CMD = 0x67
EQ_RESET_CMD = 0x6B


class LightingTheme(IntEnum):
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


class JellybeanColor(IntEnum):
    WATERMELON = 20
    VERY_BLUE = 21
    SOUR_LEMON = 22
    BUBBLEGUM = 23
    VERY_CHERRY = 24
    BLENDED = 25


class JellybeanSpeed(IntEnum):
    MODERATE = 0
    SLOW = 1
    FAST = 2


class LedDisplay(IntEnum):
    AUTO = 0
    OFF = 1
    ON = 2


class BtAutoPower(IntEnum):
    OFF = 0
    CHARGING = 1
    ALWAYS = 2


class EqPreset(IntEnum):
    STANDARD = 0x02
    SOUND_BOOST = 0x88
    CUSTOM = 0x91


@dataclass(frozen=True)
class Action:
    cmd: int
    payload: bytes
    fixed_major: int | None
    label: str


def _byte(value: int, name: str) -> int:
    if not 0 <= value <= 255:
        raise ValueError(f"{name} must be 0..255")
    return value


def lighting_theme(theme: int, beat: bool | None = None) -> list[Action]:
    """`0x49 [0, theme]`, optionally `0x49 [3, on]` for party/flicker."""
    theme = _byte(theme, "theme")
    actions = [
        Action(LIGHTING_CMD, bytes((0x00, theme)), None,
               f"lighting theme {theme}")
    ]
    if beat is not None:
        actions.append(
            Action(LIGHTING_CMD, bytes((0x03, 1 if beat else 0)), None,
                   f"party beat/flicker {'on' if beat else 'off'}")
        )
    return actions


def lighting_refresh() -> list[Action]:
    """Read-only capability/state queries: 0x49 [2], [5], [], [7]."""
    return [
        Action(LIGHTING_CMD, b"\x02", None, "lighting supported themes"),
        Action(LIGHTING_CMD, b"\x05", None, "lighting supported colours"),
        Action(LIGHTING_CMD, b"", None, "lighting current theme"),
        Action(LIGHTING_CMD, b"\x07", None, "jellybean state"),
    ]


def party_beat(enabled: bool) -> list[Action]:
    """`0x49 [3, on]`; the app sends this on touch-down/up."""
    return [
        Action(LIGHTING_CMD, bytes((0x03, 1 if enabled else 0)), None,
               f"party beat/flicker {'on' if enabled else 'off'}")
    ]


def jellybean(color: int, speed: int = int(JellybeanSpeed.MODERATE),
              beat: bool = False) -> list[Action]:
    """Select theme 26, then `0x49 [7, speed, beat, colour]`."""
    color = _byte(color, "colour")
    speed = _byte(speed, "speed")
    if speed not in {0, 1, 2}:
        raise ValueError("jellybean speed must be 0, 1 or 2")
    return [
        Action(LIGHTING_CMD, bytes((0x00, int(LightingTheme.JELLYBEAN))), None,
               "lighting theme 26 (jellybean)"),
        Action(LIGHTING_CMD, bytes((0x07, speed, 1 if beat else 0, color)),
               None, "jellybean colour/speed/beat"),
    ]


def eq_preset(preset: int) -> list[Action]:
    """`0x1F [0, preset]`; PL7 values include 0x02, 0x88 and 0x91."""
    preset = _byte(preset, "preset")
    return [Action(EQ_BANDS_CMD, bytes((0x00, preset)), None,
                   f"EQ preset 0x{preset:02x}")]


def eq_status() -> list[Action]:
    """`0x67 [00]`; the reply is an unmapped 38-byte block."""
    return [Action(EQ_STATUS_CMD, b"\x00", None, "EQ status query")]


def eq_reset() -> list[Action]:
    """`0x6B [2]`; user-EQ reset. The UI asks for confirmation first."""
    return [Action(EQ_RESET_CMD, b"\x02", None, "reset user EQ preset")]


def sleep_timer(minutes: int) -> list[Action]:
    """Fixed major 0x0D: `0x14 [1, minutes]` or `[0, 0]` to turn it off."""
    minutes = _byte(minutes, "minutes")
    payload = b"\x00\x00" if minutes == 0 else bytes((0x01, minutes))
    label = "sleep timer off" if minutes == 0 else f"sleep timer {minutes} min"
    return [Action(0x14, payload, SETTINGS_MAJOR, label)]


def settings_toggle(cmd: int, enabled: bool) -> list[Action]:
    """Settings channel one-byte toggle, `[0|1]`."""
    cmd = _byte(cmd, "command")
    return [
        Action(cmd, bytes((1 if enabled else 0,)), SETTINGS_MAJOR,
               f"{'enable' if enabled else 'disable'} 0x0d/0x{cmd:02x}")
    ]


def settings_enum(cmd: int, value: int) -> list[Action]:
    """Settings channel enum, `[value]`."""
    cmd = _byte(cmd, "command")
    value = _byte(value, "value")
    return [
        Action(cmd, bytes((value,)), SETTINGS_MAJOR,
               f"set 0x0d/0x{cmd:02x} to {value}")
    ]


def settings_number(cmd: int, value: int) -> list[Action]:
    """Settings channel numeric byte, `[value]`."""
    return settings_enum(cmd, value)


@dataclass(frozen=True)
class SettingDef:
    cmd: int
    name: str
    kind: str  # "toggle" | "enum" | "number"
    group: str
    description: str
    options: tuple[tuple[int, str], ...] = ()
    minimum: int = 0
    maximum: int = 1


# Rows from the C++ atlas settings channel (major 0x0D). Only 0x06 and 0x2D
# were written on hardware (2026-10-24); the rest are static reconstructions.
# An unresolved UI label stays unresolved here rather than being guessed.
SETTINGS: tuple[SettingDef, ...] = (
    SettingDef(0x06, "Beep sound", "toggle", "Sound",
               "Audible key/notification beep."),
    SettingDef(0x48, "Audio guidance", "toggle", "Sound", "Spoken guidance."),
    SettingDef(0x09, "DRC", "toggle", "Sound",
               "Dynamic range compression."),
    SettingDef(0x1C, "Auto volume", "toggle", "Sound",
               "Automatic volume levelling."),
    SettingDef(0x28, "User EQ enable", "toggle", "Sound",
               "Enable the user equalizer preset."),
    SettingDef(0x2D, "Auto power management", "toggle", "Power",
               "Automatic power management."),
    SettingDef(0x35, "Auto power on", "toggle", "Power", "Automatic power-on."),
    SettingDef(0x5B, "BT auto power", "enum", "Power",
               "Bluetooth power-on behaviour.",
               options=((0, "Off"), (1, "On while charging"), (2, "Always"))),
    SettingDef(0x19, "TV remote", "toggle", "Input / display",
               "TV remote control support."),
    SettingDef(0x34, "Headphone gain", "toggle", "Input / display",
               "Headphone gain."),
    SettingDef(0x37, "UAC 2.0", "toggle", "Input / display",
               "USB Audio Class 2.0 mode."),
    SettingDef(0x39, "Aux out gain", "toggle", "Input / display",
               "Auxiliary output gain."),
    SettingDef(0x49, "LED display", "enum", "Input / display",
               "Display on/off behaviour.",
               options=((0, "Auto"), (1, "Off"), (2, "On"))),
    SettingDef(0x1A, "AV sync", "number", "Input / display",
               "A/V sync offset in milliseconds.", minimum=0, maximum=255),
    SettingDef(0x07, "Toggle 0x07", "toggle", "Unresolved",
               "Getter o6() exists; UI label unresolved."),
    SettingDef(0x1D, "Toggle 0x1D", "toggle", "Unresolved",
               "Getter j6() exists; UI label unresolved."),
    SettingDef(0x33, "Toggle 0x33", "toggle", "Unresolved",
               "Getter k7() exists; UI label unresolved."),
    SettingDef(0x36, "Toggle 0x36", "toggle", "Unresolved",
               "Getter R6() exists; UI label unresolved."),
    SettingDef(0x4B, "Toggle 0x4B", "toggle", "Unresolved",
               "Getter a7() exists; UI label unresolved."),
)
