#!/usr/bin/env python3
"""Wire format for the LG XBOOM SPP protocol.

Frame (PROTOCOL.md, verified against the decompiled app for framing):

    41 54 <model> <cmd> <len> <payload...> <chk>
    chk = (-(len + sum(payload))) & 0xFF
    total length = 6 + len

This module is transport-free on purpose: importing it must work on a machine
without Bluetooth so the codec stays unit-testable. See xboom_link.py for
RFCOMM and the two CLIs for user interfaces.

Command names are the static reconstruction from PROTOCOL.md. Only the
commands listed under "on-device findings" there are runtime-observed; the
names here are labels, not proof of behaviour on a given model.
"""
from __future__ import annotations

from dataclasses import dataclass

MAGIC = b"AT"
KEEPALIVE = bytes.fromhex("4154000b0000")  # 41 54 00 0b 00 00

# minor byte -> short label (PROTOCOL.md "Command space")
COMMANDS = {
    0x02: "set volume",
    0x03: "state query",
    0x04: "handshake probe",
    0x06: "capability query",
    0x08: "capability query",
    0x0A: "play",
    0x0B: "pause",
    0x0C: "stop (inbound only)",
    0x0D: "disconnect",
    0x0E: "firmware transfer",
    0x14: "sleep timer / app-connect",
    0x16: "model/firmware query",
    0x2A: "DJ pad effect",
    0x2B: "DJ pad toggle",
    0x2E: "per-channel volume",
    0x46: "factory/reset action",
    0x47: "healing colour/status",
    0x48: "dual play",
    0x49: "lighting theme",
    0x5A: "one-touch mode",
    0x67: "equalizer status query",
    0x79: "karaoke guitar volume",
    0x71: "ultragear lighting",
    0x5E: "status query (unresolved)",
    0x20: "peer info",
    0x68: "auto-DJ",
    0x69: "mood/sound mode",
    0x6B: "EQ preset reset",
    0x6D: "lighting colour/brightness",
    0x6E: "party strobe",
    0x73: "candle effect",
    0x74: "custom lighting",
    0x75: "dot animation",
    0x76: "woofer lighting",
    0x7C: "one-touch failure report",
}

# Inbound frames are a different namespace: the same byte does not mean the
# same thing in both directions (0x0B is "pause" outbound, a keepalive reply
# inbound). 0x0A/0x0B/0x0C inbound are playback requests handled by the app's
# own player (g6.l.D), not acknowledgements. Only mappings backed by
# PROTOCOL.md are listed.
INBOUND = {
    0x02: "volume/state report",
    0x03: "device state block",
    0x0A: "play request (inbound)",
    0x0B: "pause request (inbound)",
    0x0C: "stop request (inbound)",
    0x0D: "disconnect ack",
    0x14: "app-connect request",
    0x16: "query reply",
    0x06: "capability reply",
    0x08: "capability reply",
    0x3F: "feature state",
    0x5F: "feature state",
    0x1F: "EQ preset/state",
    0x20: "peer info",
    0x48: "dual-play state",
    0x49: "lighting state",
    0x5E: "status reply (unresolved)",
}

# Commands that write firmware or reset the speaker. Interactive callers
# refuse these on the generic `send` path; `raw` remains the explicit escape.
RISKY_COMMANDS = {
    0x0E: "firmware file transfer",
    0x46: "factory/reset action",
}


@dataclass(frozen=True)
class Frame:
    model: int
    cmd: int
    payload: bytes
    raw: bytes
    ok: bool


def checksum(length: int, payload: bytes) -> int:
    return (-(length + sum(payload))) & 0xFF


def build(model: int, cmd: int, payload: bytes = b"") -> bytes:
    """Build one frame. model/cmd are masked to a byte, payload must fit len."""
    if len(payload) > 255:
        raise ValueError("payload must be 0..255 bytes")
    body = MAGIC + bytes([model & 0xFF, cmd & 0xFF, len(payload)]) + payload
    return body + bytes([checksum(len(payload), payload)])


def parse_stream(buf: bytes) -> tuple[list[Frame], bytes]:
    """Parse every complete frame in `buf`.

    Returns (frames, unconsumed_tail). The tail starts at the first byte of a
    not-yet-complete frame (or a lone 'A' that may start the magic) so callers
    can keep appending socket data without losing a frame split across reads.
    Garbage between frames is skipped.
    """
    frames: list[Frame] = []
    i = 0
    while True:
        start = buf.find(MAGIC, i)
        if start < 0:
            tail = buf[-1:] if buf.endswith(b"A") else b""
            return frames, tail
        if start + 6 > len(buf):
            return frames, buf[start:]
        length = buf[start + 4]
        total = 6 + length
        if start + total > len(buf):
            return frames, buf[start:]
        raw = buf[start:start + total]
        payload = raw[5:5 + length]
        ok = checksum(length, payload) == raw[5 + length]
        frames.append(Frame(raw[2], raw[3], payload, raw, ok))
        i = start + total


def hx(data: bytes) -> str:
    return " ".join(f"{byte:02x}" for byte in data)


def describe(frame: Frame, inbound: bool = False) -> str:
    """Human annotation for a frame.

    Direction matters: inbound command bytes are a different namespace, so an
    inbound 0x0B is only called a keepalive reply (or a pause request from the
    speaker), never just "pause".
    """
    notes = []
    if inbound:
        if (frame.cmd == 0x0B and frame.model == 0x00
                and frame.payload == b"\x07"):
            notes.append("keepalive reply")
        elif frame.cmd in INBOUND:
            notes.append(INBOUND[frame.cmd])
        else:
            notes.append(f"inbound 0x{frame.cmd:02x}")
    elif frame.cmd in COMMANDS:
        notes.append(COMMANDS[frame.cmd])

    if frame.cmd == 0x16 and len(frame.payload) >= 3:
        notes.append(f"firmware 0.{frame.payload[1]}.{frame.payload[2]}")
    elif frame.cmd == 0x49 and inbound and frame.payload:
        from xboom_atlas import JellybeanColor, LightingTheme
        subtype = frame.payload[0]
        if subtype == 0 and len(frame.payload) >= 2:
            value = frame.payload[1]
            try:
                name = LightingTheme(value).name.lower().replace("_", " ")
            except ValueError:
                name = f"0x{value:02x}"
            notes.append(f"theme {name} ({value})")
        elif subtype == 2 and len(frame.payload) >= 2:
            names = []
            for value in frame.payload[1:]:
                try:
                    names.append(LightingTheme(value).name.lower()
                                 .replace("_", " "))
                except ValueError:
                    names.append(f"0x{value:02x}")
            notes.append("supported themes: " + ", ".join(names))
        elif subtype == 5 and len(frame.payload) >= 3:
            pos = 1
            while pos + 1 < len(frame.payload):
                theme = frame.payload[pos]
                count = frame.payload[pos + 1]
                colors = frame.payload[pos + 2:pos + 2 + count]
                if len(colors) != count:
                    break
                try:
                    theme_name = LightingTheme(theme).name.lower().replace("_", " ")
                except ValueError:
                    theme_name = f"0x{theme:02x}"
                names = []
                for value in colors:
                    try:
                        names.append(JellybeanColor(value).name.lower()
                                     .replace("_", " "))
                    except ValueError:
                        names.append(f"0x{value:02x}")
                notes.append(f"{theme_name}: " + ", ".join(names))
                pos += 2 + count
        elif subtype == 7 and len(frame.payload) >= 4:
            speed = {1: "slow", 0: "moderate", 2: "fast"}.get(
                frame.payload[1], str(frame.payload[1]))
            beat = "on" if frame.payload[2] else "off"
            try:
                color = JellybeanColor(frame.payload[3]).name.lower() \
                    .replace("_", " ")
            except ValueError:
                color = f"0x{frame.payload[3]:02x}"
            notes.append(f"jellybean speed={speed} beat={beat} colour={color}")
    elif frame.cmd == 0x02 and len(frame.payload) >= 2:
        notes.append(f"level {frame.payload[1]}")
    elif frame.cmd == 0x1F:
        if len(frame.payload) == 2 and frame.payload[0] == 0:
            notes.append(f"preset 0x{frame.payload[1]:02x}")
        elif frame.payload:
            notes.append("EQ state")
    return ", ".join(notes)


def fmt(frame: Frame, annotate: bool = True, raw: bool = True,
        inbound: bool = False) -> str:
    note = f" ; {describe(frame, inbound)}" if annotate else ""
    bad = "" if frame.ok else "  BAD-CHK"
    text = (f"m={frame.model:02x} c={frame.cmd:02x} "
            f"len={len(frame.payload)} p=[{hx(frame.payload)}]{note}{bad}")
    if raw:
        text += f"  raw=[{hx(frame.raw)}]"
    return text
