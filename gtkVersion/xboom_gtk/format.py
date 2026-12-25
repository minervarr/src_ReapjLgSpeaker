"""Display and input formatting helpers."""

from __future__ import annotations

import re

from . import ffi
from .state import Snapshot

_FRAME_KINDS = {
    0: "unknown",
    1: "keepalive",
    2: "keepalive reply",
    3: "query",
    4: "query reply",
    5: "app connect",
    6: "app connect ack",
    7: "play request",
    8: "pause request",
    9: "stop request",
    10: "transport",
    11: "volume",
    12: "volume report",
    13: "state block",
    14: "equalizer",
    15: "equalizer report",
    16: "lighting",
    17: "lighting report",
    18: "mood",
    19: "mood report",
    20: "dual play",
    21: "settings",
    22: "sleep timer",
    23: "one-touch",
    24: "karaoke",
    25: "usb",
    26: "firmware",
    27: "device info",
    28: "handshake",
    29: "other",
}


def hex_bytes(data: bytes, *, compact: bool = False) -> str:
    if not data:
        return ""
    if compact:
        return data.hex()
    return " ".join(f"{byte:02x}" for byte in data)


def parse_hex(text: str) -> bytes:
    """Accept '41 54 07', '415407', '0x41, 0x54' and mixed separators."""
    cleaned = text.strip()
    if not cleaned:
        return b""
    cleaned = cleaned.replace("0x", "").replace("0X", "")
    cleaned = re.sub(r"[\s,;:_-]+", "", cleaned)
    if len(cleaned) % 2 != 0:
        raise ValueError("hex input has an odd number of digits")
    try:
        return bytes.fromhex(cleaned)
    except ValueError as exc:
        raise ValueError("invalid hex input") from exc


def direction_name(direction: int) -> str:
    return "RX" if direction == ffi.XB_INBOUND else "TX"


def frame_kind_name(kind: int) -> str:
    return _FRAME_KINDS.get(kind, f"kind {kind}")


_EQ_PRESETS = {0x02: "Standard", 0x88: "Sound Boost", 0x91: "Custom"}
_SPEEDS = {0: "Moderate", 1: "Slow", 2: "Fast"}


def eq_preset_name(value: int | None) -> str:
    if value is None:
        return "unknown"
    return _EQ_PRESETS.get(value, "other")


def jellybean_speed_name(value: int) -> str:
    return _SPEEDS.get(value, f"speed {value}")


def friendly_name(name: str, value: int, prefix: str) -> str:
    """Title-case a core name, falling back to '<prefix> <value>'."""
    if not name or name == "unknown":
        return f"{prefix} {value}"
    return name.title()


def lighting_theme_name(value: int | None) -> str:
    if value is None:
        return "unknown"
    return ffi.decode(ffi.get_lib().xb_lighting_theme_name(value))


def lighting_mood_name(value: int | None) -> str:
    if value is None:
        return "unknown"
    return ffi.decode(ffi.get_lib().xb_lighting_mood_name(value))


def jellybean_color_name(value: int | None) -> str:
    if value is None:
        return "unknown"
    return ffi.decode(ffi.get_lib().xb_jellybean_color_name(value))


def mystyle_color_name(value: int | None) -> str:
    if value is None:
        return "unknown"
    return ffi.decode(ffi.get_lib().xb_mystyle_color_name(value))


def snapshot_summary(snapshot: Snapshot) -> str:
    parts = [
        f"model 0x{snapshot.model:02x}",
        f"volume {snapshot.volume_text}",
    ]
    if snapshot.firmware is not None:
        parts.append(f"firmware {snapshot.firmware_text}")
    return ", ".join(parts)
