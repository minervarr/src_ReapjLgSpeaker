#!/usr/bin/env python3
"""One-shot command-line control for LG XBOOM speakers.

This is the scriptable front end; `xboom.py menu` keeps the interactive menu.
Both share `xboom_session.Session` and `xboom_atlas` for command labels, so a
command cannot exist in one and be missing in the other.

Usage:
  xboom volume 15                              # auto-select / last device
  xboom devices                                # BlueZ list, ranked
  xboom --addr AA:BB:CC:DD:EE:FF volume 15
  xboom --addr "LG-PL7" volume 15              # name or MAC
  xboom --addr AA:BB:CC:DD:EE:FF lighting color 255 0 0 --brightness 80
  xboom --addr AA:BB:CC:DD:EE:FF lighting jellybean sour-lemon
  xboom --addr AA:BB:CC:DD:EE:FF sound auto-dj shuffle
  xboom --addr AA:BB:CC:DD:EE:FF send 7 0x49 00 01
  xboom stop                                  # pause the host media player
  xboom play                                  # resume the host media player
  xboom send 7 0x0b                           # raw SPP display notification
  xboom --dry-run send 7 0x02 1e 0f
  xboom decode '41 54 07 16 03 00 0a 05 ee'
  xboom capture evidence/capture-volume.btsnoop

In a terminal, omitted commands, sub-actions and required values are filled
from numbered menus:

  xboom                                        # choose a command
  xboom lighting                               # choose theme/jellybean/mood/...
  xboom lighting theme                         # choose an LED theme/pattern
  xboom lighting mood                          # choose a lighting mood
  xboom lighting color 255 0 0                 # mood RGB (device-dependent)
  xboom lighting jellybean sour-lemon          # PL7 colour grid
  xboom lighting jellybean sour-lemon --beat on --speed fast
  xboom lighting theme party --beat on         # party beat/flicker effect
  xboom lighting supported                     # what this device advertises

Scripts are never prompted: if stdin/stdout is not a terminal (or `--json` is
used), missing arguments are still a usage error. Global options go before or after
the sub-command. Every SPP action prints the exact frame it sends; transport
commands print the local `playerctl` command. `--json` moves human text to
stderr and prints one JSON object on stdout.

Evidence discipline: commands whose payload was reconstructed statically are
labelled as such in the help text. A frame is never sent just because it "looks
right" — see PROTOCOL.md for the call site behind each command.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time

import xboom_atlas as atlas
import xboom_devices
import xboom_media
from xboom_link import ConnectError
from xboom_proto import (
    RISKY_COMMANDS,
    build,
    describe,
    fmt,
    hx,
    parse_stream,
)
from xboom_session import (
    DEFAULT_MODEL,
    DEFAULT_STATE,
    DEFAULT_VOL_MAX,
    Console,
    Session,
)

RISKY_PAYLOADS = {
    (0x46, b"\x01\x00\x00"): "factory/reset action",
}

# Numbered values for the interactive picker. These are labels, not a second
# command table: the parser and xboom_atlas own the actual commands and bytes.
ON_OFF_MENU = tuple((member.value, member.name.lower()) for member in atlas.OnOff)
LIGHTING_THEME_MENU = tuple(
    (member.value, member.name.lower().replace("_", " "))
    for member in atlas.LightingTheme
)
LIGHTING_MOOD_MENU = tuple(
    (member.value, member.name.lower().replace("_", " "))
    for member in atlas.LightingMood
)
MY_STYLE_MENU = tuple(
    (member.value, member.name.lower().replace("_", " "))
    for member in atlas.MyStyleColor
)
JELLYBEAN_MENU = tuple(
    (member.value, member.name.lower().replace("_", " "))
    for member in atlas.JellybeanColor
)
LIGHTING_SPEED_MENU = (("slow", "slow"), ("moderate", "moderate"),
                       ("fast", "fast"))


def lighting_name(enum, value: int | None) -> str:
    """Human label for a LightingTheme/LightingMood value."""
    if value is None:
        return "unknown"
    for member in enum:
        if member.value == value:
            return member.name.lower().replace("_", " ")
    return f"0x{value:02x}"


EQ_PRESET_MENU = (
    (0x02, "Standard (0x02)"),
    (0x88, "SOUND BOOST (0x88)"),
    (0x91, "Custom (0x91)"),
)
SETTING_LABELS = {
    "beep": "beep sound",
    "drc": "DRC (dynamic range compression)",
    "tv-remote": "TV remote",
    "auto-volume": "auto volume",
    "auto-power-management": "auto power management",
    "headphone-gain": "headphone gain",
    "auto-power-on": "auto power on",
    "uac2": "USB audio class 2.0",
    "aux-out-gain": "aux-out gain",
    "audio-guidance": "audio guidance",
    "led-display": "LED display",
    "bt-auto-power-on": "Bluetooth auto power on",
    "usb-stereo": "USB stereo/surround",
    "preset-sequence": "radio preset sequence",
    "av-sync": "A/V sync (ms)",
    "toggle": "raw settings toggle",
}


# ------------------------------------------------------------------ helpers

def parse_int(text: str) -> int:
    try:
        return int(text, 0)
    except ValueError:
        try:
            return int(text, 10)
        except ValueError as exc:
            raise argparse.ArgumentTypeError(f"not an integer: {text!r}") from exc


def byte(text: str) -> int:
    value = parse_int(text)
    if not 0 <= value <= 255:
        raise argparse.ArgumentTypeError("expected 0..255")
    return value


def ranged_int(low: int, high: int, label: str):
    def parse(text: str) -> int:
        value = parse_int(text)
        if not low <= value <= high:
            raise argparse.ArgumentTypeError(f"expected {label}")
        return value
    return parse


signed16 = ranged_int(-32768, 32767, "-32768..32767")


def percent_or_int(text: str, maximum: int) -> int:
    if text.endswith("%"):
        try:
            value = float(text[:-1])
        except ValueError as exc:
            raise argparse.ArgumentTypeError(f"not a percentage: {text!r}") from exc
        if not math.isfinite(value):
            raise argparse.ArgumentTypeError(f"not a percentage: {text!r}")
        return max(0, min(maximum, round(maximum * value / 100)))
    return max(0, min(maximum, parse_int(text)))


def on_off(text: str) -> int:
    low = text.strip().lower()
    if low in ("on", "1", "true", "yes"):
        return 1
    if low in ("off", "0", "false", "no"):
        return 0
    raise argparse.ArgumentTypeError("expected on or off")


def _enum_value(enum, label: str):
    """argparse type: enum member name (underscores/dashes/spaces) or a byte."""
    def parse(text: str) -> int:
        token = str(text).strip().lower().replace("_", " ").replace("-", " ")
        for member in enum:
            if token == member.name.lower().replace("_", " "):
                return member.value
        try:
            return byte(text)
        except argparse.ArgumentTypeError as exc:
            names = ", ".join(member.name.lower().replace("_", " ")
                              for member in enum)
            raise argparse.ArgumentTypeError(
                f"expected {label} name ({names}) or 0..255") from exc
    return parse


lighting_theme = _enum_value(atlas.LightingTheme, "lighting theme")
lighting_mood = _enum_value(atlas.LightingMood, "lighting mood")
my_style_color = _enum_value(atlas.MyStyleColor, "My Style colour")
jellybean_color = _enum_value(atlas.JellybeanColor, "jellybean colour")


def hex_bytes(text: str) -> bytes:
    cleaned = text.replace(" ", "").replace(":", "").replace("-", "")
    if not cleaned:
        return b""
    try:
        return bytes.fromhex(cleaned)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"bad hex: {text!r}") from exc


def _devices(console: Console, args) -> int:
    try:
        adapter, found = xboom_devices.list_devices()
    except xboom_devices.DeviceError as exc:
        console.write(str(exc))
        return 1
    selected = xboom_devices.load_last()
    if args.json:
        print(json.dumps({
            "ok": True,
            "adapter": {"addr": adapter.addr, "name": adapter.name,
                        "powered": adapter.powered},
            "devices": [device.as_json() for device in found],
            "selected": selected,
        }, indent=2))
        return 0
    console.write(xboom_devices.format_table(adapter, found, selected))
    return 0


def resolve_addr(args, console: Console) -> str:
    try:
        return xboom_devices.resolve(
            args.addr,
            allow_prompt=args.pick or sys.stdin.isatty(),
            console=console,
        ).addr
    except xboom_devices.DeviceError as exc:
        raise SystemExit(str(exc)) from exc


class Collector:
    """Collects inbound frames while a one-shot command waits for replies."""

    def __init__(self) -> None:
        self.frames = []

    def __call__(self, frame) -> None:
        self.frames.append(frame)


# ------------------------------------------------------------------ result

class Result:
    def __init__(self, command: str) -> None:
        self.command = command
        self.frames: list[bytes] = []
        self.notes: list[str] = []
        self.extra: dict = {}
        self.error: str | None = None
        self.dry = False

    def sent(self, frame: bytes, note: str = "") -> None:
        self.frames.append(frame)
        if note:
            self.notes.append(note)

    def as_json(self, session: Session | None, replies: list) -> dict:
        payload = {
            "ok": self.error is None,
            "command": self.command,
            "dry_run": bool(self.dry or (session and session.dry)),
            "frames": [hx(frame) for frame in self.frames],
            "notes": self.notes,
            "replies": [{
                "major": frame.model,
                "cmd": frame.cmd,
                "payload": hx(frame.payload),
                "checksum_ok": frame.ok,
                "label": describe(frame, inbound=True),
            } for frame in replies if _manual_reply(frame)],
        }
        if session is not None:
            payload.update({
                "addr": session.addr,
                "channel": session.channel,
                "model": session.model,
                "state": session.state,
                "peer_id": session.peer_id,
                "last_volume": session.last_volume,
                "rx": session.rx_count,
                "tx": session.tx_count,
            })
        if self.error:
            payload["error"] = self.error
        payload.update(self.extra)
        return payload


# ------------------------------------------------------------------ actions

def act_status(session: Session, args, result: Result, console: Console) -> None:
    if args.full:
        session.query_all()
        time.sleep(0.9)
        if (session.lighting_theme == atlas.LightingTheme.JELLYBEAN
                and session.lighting_jellybean is None):
            session.send(build(session.model, 0x49, b"\x07"),
                         "jellybean state query")
            _wait_until(lambda: session.lighting_jellybean is not None, 0.6)
    elif args.query or args.state_block:
        if args.query:
            session.query()
        if args.state_block:
            session.query_state()
        time.sleep(0.6)
    result.extra.update({
        "model": session.model,
        "state": session.state,
        "peer_id": session.peer_id,
        "volume": session.last_volume,
        "reported_volume": session.reported_volume,
        "vol_max": session.vol_max,
        "firmware": session.firmware,
        "state_block": None if session.state_block is None
        else hx(session.state_block),
        "eq_preset": session.eq_preset,
        "eq_block": None if session.eq_block is None else hx(session.eq_block),
        "dual_play": None if session.dual_play_block is None
        else hx(session.dual_play_block),
        "lighting": {str(k): hx(v) for k, v in session.lighting_blocks.items()},
        "lighting_theme": session.lighting_theme,
        "lighting_theme_name": (None if session.lighting_theme is None
                                else lighting_name(atlas.LightingTheme,
                                                   session.lighting_theme)),
        "lighting_mood": session.lighting_mood,
        "lighting_mood_name": (None if session.lighting_mood is None
                               else lighting_name(atlas.LightingMood,
                                                  session.lighting_mood)),
        "lighting_supported": (None if session.lighting_supported is None
                               else list(session.lighting_supported)),
        "lighting_colors": {str(k): list(v)
                            for k, v in session.lighting_colors.items()},
        "lighting_jellybean": (None if session.lighting_jellybean is None
                               else {"speed": session.lighting_jellybean[0],
                                     "beat": session.lighting_jellybean[1],
                                     "color": session.lighting_jellybean[2]}),
        "mood_supported": session.mood_supported,
    })
    if args.json:
        return
    console.write(f"addr      {session.addr}")
    console.write(f"channel   {session.channel if session.channel is not None else '-'}")
    console.write(f"model     0x{session.model:02x} (outgoing major)")
    console.write("peer id   " + ("unknown" if session.peer_id is None
                                  else f"0x{session.peer_id:02x} (from query; not applied)"))
    firmware = "-" if session.firmware is None else \
        f"0.{session.firmware[0]}.{session.firmware[1]}"
    console.write(f"firmware  {firmware}")
    console.write(f"state     0x{session.state:02x} (volume frames)")
    level = session.reported_volume if session.reported_volume is not None \
        else session.last_volume
    volume = "unknown" if level is None else f"{level}/{session.vol_max}"
    console.write(f"volume    {volume}"
                  + ("" if level is None else " (reported)"))
    console.write(f"frames    rx={session.rx_count} tx={session.tx_count}")
    if session.state_block is not None:
        console.write(f"state blk {hx(session.state_block)}")
    if session.eq_preset is not None:
        console.write(f"eq preset 0x{session.eq_preset:02x}")
    if session.eq_block is not None:
        console.write(f"eq block  {hx(session.eq_block)}")
    if session.dual_play_block is not None:
        console.write(f"dual play {hx(session.dual_play_block)}")
    for subtype, block in sorted(session.lighting_blocks.items()):
        console.write(f"lighting  {hx(block)}")
    if session.lighting_theme is not None:
        console.write(f"light theme 0x{session.lighting_theme:02x} "
                      f"({lighting_name(atlas.LightingTheme, session.lighting_theme)})")
    if session.lighting_mood is not None:
        console.write(f"light mood  0x{session.lighting_mood:02x} "
                      f"({lighting_name(atlas.LightingMood, session.lighting_mood)})")
    if session.lighting_supported is not None:
        console.write("light supp " + _theme_summary(session.lighting_supported))
    if session.lighting_jellybean is not None:
        speed, beat, color = session.lighting_jellybean
        speed_name = {1: "slow", 0: "moderate", 2: "fast"}.get(speed, str(speed))
        console.write("jellybean   " + f"speed={speed_name} "
                      f"beat={'on' if beat else 'off'} "
                      f"colour={lighting_name(atlas.JellybeanColor, color)}")
    for theme, colors in sorted(session.lighting_colors.items()):
        console.write(f"light col  {theme} "
                      f"({lighting_name(atlas.LightingTheme, theme)}): "
                      f"{_color_summary(theme, colors)}")
    if session.mood_supported is not None:
        console.write("mood path  " + ("supported" if session.mood_supported
                                       else "not supported"))
    if session.last_frame is not None:
        console.write(f"last rx   {fmt(session.last_frame, inbound=True)}")


def act_volume(session: Session, args, result: Result, console: Console) -> None:
    token = args.level
    if token in ("up", "+", "down", "-"):
        base = args.base
        if base is None:
            base = session.last_volume
        if base is None:
            base = session.refresh_volume()
        if base is None:
            result.error = ("the speaker did not report a level; pass --base N "
                            "for the first step, or set an absolute level")
            return
        delta = 1 if token in ("up", "+") else -1
        level = max(0, min(session.vol_max, base + delta))
    else:
        try:
            level = percent_or_int(token, session.vol_max)
        except argparse.ArgumentTypeError as exc:
            result.error = str(exc)
            return
    frame = build(session.model, 0x02, bytes([session.state & 0xFF, level]))
    session.send(frame, f"volume {level}/{session.vol_max}")
    session.last_volume = level
    result.sent(frame, f"volume {level}")
    result.extra["volume"] = level


def _simple(session: Session, cmd: int, payload: bytes, note: str,
            result: Result) -> None:
    frame = build(session.model, cmd, payload)
    session.send(frame, note)
    result.sent(frame, note)


def run_transport(args, result: Result, console: Console) -> int:
    """Control the host media player through MPRIS/PipeWire.

    SPP has no transport control: outbound 0x0A/0x0B are display
    notifications for the app's local player, and 0x0C is inbound-only. A raw
    frame remains available through `send` for protocol experiments.
    """
    try:
        outcome = xboom_media.control(args.op, dry_run=bool(args.dry_run))
    except KeyboardInterrupt:
        return 130
    result.extra["media"] = outcome.as_json()
    if outcome.error:
        result.error = outcome.error
        _emit(result, None, [], args, console)
        return 2
    console.write(f"media     {outcome.summary()}")
    _emit(result, None, [], args, console)
    return 0


def act_query(session: Session, args, result: Result, console: Console) -> None:
    session.query()
    result.sent(build(0x00, 0x16), "query (controller)")
    result.sent(build(0x0D, 0x16), "query model/firmware")


def act_eq(session: Session, args, result: Result, console: Console) -> None:
    if args.eq_action == "bands":
        values = [args.first, args.second]
        if args.third is not None:
            values.append(args.third)
            payload = bytes([atlas.Eq.CHANGE_SPECIFIC_BAND_LEVEL] + values)
        else:
            # The app's two-band dialog uses sub-type 3 (i7/f0.java:193);
            # the three-band dialog uses sub-type 1 (i7/f0.java:196).
            payload = bytes([atlas.Eq.NOTIFY_EDIT_MODE] + values)
        _simple(session, 0x1F, payload, f"eq bands {values}", result)
    elif args.eq_action == "preset":
        payload = bytes([0, args.preset & 0xFF])
        _simple(session, 0x1F, payload, f"eq preset {args.preset}", result)
    elif args.eq_action == "enable":
        payload = bytes([0, args.mask & 0xFF])
        _simple(session, 0x5C, payload, f"eq enable mask 0x{args.mask:02x}", result)
    elif args.eq_action == "reset":
        _simple(session, 0x6B, bytes([atlas.Eq.RESET]), "eq preset reset", result)
    elif args.eq_action == "user":
        data = hex_bytes("".join(args.hex))
        if len(data) not in (4, 69):
            result.error = "user EQ payload must be 4 or 69 bytes"
            return
        _simple(session, 0x70, data, f"user eq ({len(data)} bytes)", result)
    elif args.eq_action == "status":
        _simple(session, 0x67, b"\x00", "eq status query", result)


def act_dj(session: Session, args, result: Result, console: Console) -> None:
    if args.dj_action == "pad":
        payload = bytes([args.pad & 0xFF, args.mask & 0xFF])
        _simple(session, 0x2B, payload, f"DJ pad {args.pad} mask 0x{args.mask:02x}",
                result)
    elif args.dj_action == "effect":
        payload = bytes([args.pad & 0xFF] + args.values)
        _simple(session, 0x2A, payload, f"DJ pad {args.pad} effect", result)
    elif args.dj_action == "cue":
        subtype = 0 if args.cue_action == "move" else 1
        side = 0 if args.side == "left" else 1
        _simple(session, 0x60, bytes([subtype, side]),
                f"DJ cue {args.cue_action} {args.side}", result)
    elif args.dj_action == "jog":
        if not -32768 <= args.angle <= 32767:
            result.error = "angle must fit in a signed 16-bit value"
            return
        side = 0 if args.side == "left" else 1
        raw = args.angle & 0xFFFF
        payload = bytes([side, ((raw >> 8) & 0xFF) | 0x80, raw & 0xFF])
        _simple(session, 0x64, payload, f"DJ jog {args.side} {args.angle}", result)
    elif args.dj_action == "params":
        payload = bytes([args.pad & 0xFF]) + hex_bytes("".join(args.values))
        _simple(session, 0x63, payload, f"DJ pad {args.pad} params", result)
    elif args.dj_action == "toggle":
        _simple(session, 0x61, bytes([0, args.state]), f"DJ toggle {args.state}",
                result)


def _wait_until(predicate, seconds: float) -> bool:
    """Poll a session-learned value without inventing a fixed protocol sleep."""
    deadline = time.monotonic() + max(0.0, seconds)
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.03)
    return bool(predicate())


def _theme_summary(themes: tuple[int, ...] | None) -> str:
    if not themes:
        return "unknown"
    return ", ".join(f"{value} {lighting_name(atlas.LightingTheme, value)}"
                     for value in themes)


def _color_summary(theme: int, colors: tuple[int, ...] | None) -> str:
    if not colors:
        return "unknown"
    if theme == atlas.LightingTheme.JELLYBEAN:
        return ", ".join(f"{value} {lighting_name(atlas.JellybeanColor, value)}"
                         for value in colors)
    return ", ".join(f"0x{value:02x}" for value in colors)


def _ensure_lighting_themes(session: Session,
                            wait: float = 0.9) -> tuple[int, ...] | None:
    """Read the device-advertised theme list; None means the device was silent."""
    if session.dry:
        return None
    if session.lighting_supported is not None:
        return session.lighting_supported
    session.send(build(session.model, 0x49, b"\x02"),
                 "lighting supported themes query")
    _wait_until(lambda: session.lighting_supported is not None, wait)
    return session.lighting_supported


def _ensure_lighting_colors(session: Session,
                            wait: float = 0.6) -> dict[int, tuple[int, ...]]:
    if session.dry:
        return {}
    if session.lighting_colors:
        return session.lighting_colors
    session.send(build(session.model, 0x49, b"\x05"),
                 "lighting colour lists query")
    _wait_until(lambda: bool(session.lighting_colors), wait)
    return session.lighting_colors


def _ensure_mood_support(session: Session, wait: float = 1.0) -> bool | None:
    """Probe the mood path; the PL7 does not answer and has no mood lighting."""
    if session.dry:
        return None
    if session.mood_supported is not None:
        return session.mood_supported
    session.send(build(session.model, 0x69,
                       bytes([atlas.Mood.CURRENT_STATUS])), "mood status query")
    session.send(build(session.model, 0x69,
                       bytes([atlas.Mood.SUPPORTED_MOOD_LIST])),
                 "mood list query")
    if _wait_until(lambda: session.mood_supported is not None, wait):
        return True
    session.mood_supported = False
    return False


def _lighting_action_names(caps: dict | None) -> set[str] | None:
    """Actions the connected speaker can actually use, or None if unknown."""
    if not caps:
        return None
    themes = caps.get("themes")
    if themes is None:
        return None
    allowed = {"supported"}
    if themes:
        allowed.add("theme")
    if atlas.LightingTheme.JELLYBEAN in themes:
        allowed.add("jellybean")
    if atlas.LightingTheme.MY_STYLE in themes:
        allowed.add("my-style")
    if caps.get("mood"):
        allowed.update({"brightness", "color", "party", "candle", "mood"})
    return allowed


def _preflight_lighting(args, console: Console) -> dict | None:
    """Open once, learn the lighting lists, and keep the session for the action.

    Interactive menus are then filtered to the actions and values the speaker
    advertises.  Failure is non-fatal: the caller shows the full menu and the
    action reports the connection error.
    """
    if getattr(args, "dry_run", False):
        return None
    existing = getattr(args, "_pre_session", None)
    if existing is not None and not existing.closed:
        return getattr(args, "_lighting_caps", None)
    try:
        addr = resolve_addr(args, console)
    except SystemExit as exc:
        console.write(str(exc))
        return None
    args.addr = addr
    session = Session(addr.upper(), args.channel, False,
                      model=args.model, state=args.volume_state,
                      vol_max=args.vol_max, timeout=args.timeout,
                      console=console,
                      keepalive=not args.no_keepalive,
                      auth=not args.no_auth)
    try:
        session.open()
    except (ConnectError, OSError) as exc:
        console.write(f"could not probe lighting capabilities: {exc}")
        console.write("hint: the speaker usually allows one SPP client; "
                      "disconnect the phone app first")
        return None
    console.write("checking lighting capabilities...")
    session.send(build(session.model, 0x49, b"\x02"), quiet=True)
    session.send(build(session.model, 0x49, b"\x05"), quiet=True)
    session.send(build(session.model, 0x49), quiet=True)
    session.send(build(session.model, 0x69,
                       bytes([atlas.Mood.CURRENT_STATUS])), quiet=True)
    session.send(build(session.model, 0x69,
                       bytes([atlas.Mood.SUPPORTED_MOOD_LIST])), quiet=True)
    _wait_until(lambda: session.lighting_supported is not None, 1.2)
    if session.lighting_supported is not None and not session.lighting_colors:
        _wait_until(lambda: bool(session.lighting_colors), 0.4)
    _wait_until(lambda: session.lighting_theme is not None, 0.5)
    if session.lighting_theme == atlas.LightingTheme.JELLYBEAN:
        session.send(build(session.model, 0x49, b"\x07"), quiet=True)
        _wait_until(lambda: session.lighting_jellybean is not None, 0.6)
    _wait_until(lambda: session.mood_supported is not None, 0.8)
    if session.mood_supported is None:
        session.mood_supported = False
    caps = {
        "themes": session.lighting_supported,
        "colors": dict(session.lighting_colors),
        "mood": bool(session.mood_supported),
        "current_theme": session.lighting_theme,
        "jellybean": session.lighting_jellybean,
    }
    args._pre_session = session
    args._lighting_caps = caps
    if caps["themes"] is None:
        console.write("the speaker did not report a theme list; showing all actions")
    return caps


def act_lighting(session: Session, args, result: Result, console: Console) -> None:
    action = args.lighting_action
    if action == "supported":
        themes = _ensure_lighting_themes(session, wait=max(0.9, args.wait))
        if themes is None:
            result.error = "speaker did not report a supported-theme list"
            return
        colors = _ensure_lighting_colors(session, wait=0.6)
        if session.lighting_theme is None:
            session.send(build(session.model, 0x49),
                         "lighting current status")
            _wait_until(lambda: session.lighting_theme is not None, 0.6)
        if (session.lighting_theme == atlas.LightingTheme.JELLYBEAN
                and session.lighting_jellybean is None):
            session.send(build(session.model, 0x49, b"\x07"),
                         "jellybean state query")
            _wait_until(lambda: session.lighting_jellybean is not None, 0.6)
        mood = _ensure_mood_support(session, wait=1.0)
        console.write("supported themes:")
        for value in themes:
            current = "" if session.lighting_theme != value else "  (current)"
            console.write(f"  {value:3d}  "
                          f"{lighting_name(atlas.LightingTheme, value)}{current}")
        for theme, ids in sorted(colors.items()):
            if not ids:
                continue
            console.write(f"theme {theme} ({lighting_name(atlas.LightingTheme, theme)}) "
                          "colours:")
            for value in ids:
                label = (lighting_name(atlas.JellybeanColor, value)
                         if theme == atlas.LightingTheme.JELLYBEAN
                         else f"0x{value:02x}")
                console.write(f"  {value:3d}  {label}")
        if atlas.LightingTheme.JELLYBEAN in themes:
            console.write("jellybean     colour, speed, BEAT LIGHTING")
        if session.lighting_jellybean is not None:
            speed, beat, color = session.lighting_jellybean
            speed_name = {1: "slow", 0: "moderate", 2: "fast"}.get(
                speed, str(speed))
            console.write("current jellybean  " + f"speed={speed_name} "
                          f"beat={'on' if beat else 'off'} "
                          f"colour={lighting_name(atlas.JellybeanColor, color)}")
        if any(theme in themes for theme in (atlas.LightingTheme.PARTY,
                                             atlas.LightingTheme.WATER,
                                             atlas.LightingTheme.FOREST)):
            console.write("party/water/forest  beat/flicker effect")
        console.write("mood lighting  " + ("supported" if mood else "not supported"))
        result.extra.update({
            "lighting_supported": list(themes),
            "lighting_colors": {str(k): list(v) for k, v in colors.items()},
            "mood_supported": bool(mood),
        })
        return

    themes = _ensure_lighting_themes(session, wait=max(0.9, args.wait))
    if action == "theme":
        theme = args.theme & 0xFF
        if themes is not None and theme not in themes:
            result.error = (f"theme {theme} "
                            f"({lighting_name(atlas.LightingTheme, theme)}) is not "
                            f"supported; supported: {_theme_summary(themes)}")
            return
        touch_themes = {int(atlas.LightingTheme.PARTY),
                        int(atlas.LightingTheme.FIREWORK),
                        int(atlas.LightingTheme.SPACE),
                        int(atlas.LightingTheme.WATER),
                        int(atlas.LightingTheme.FOREST)}
        if args.beat is not None and theme not in touch_themes:
            result.error = (f"theme {theme} does not use the beat/flicker "
                            "control; use `lighting jellybean --beat` for "
                            "Jellybean (26)")
            return
        if themes is None and not session.dry:
            console.write("warning: speaker did not report supported themes; "
                          "sending anyway")
        _simple(session, 0x49, bytes([0, theme]),
                f"lighting theme {theme}", result)
        if args.beat is not None:
            _simple(session, 0x49, bytes([3, args.beat & 1]),
                    f"lighting theme {theme} beat/flicker "
                    f"{'on' if args.beat else 'off'}", result)
        return
    if action == "my-style":
        if themes is not None and atlas.LightingTheme.MY_STYLE not in themes:
            result.error = ("My Style is not supported by this speaker; "
                            f"supported themes: {_theme_summary(themes)}. "
                            "The PL7 has no arbitrary-RGB path; use "
                            "`lighting theme forest` or `lighting jellybean ...`.")
            return
        if themes is None and not session.dry:
            console.write("warning: speaker did not report supported themes; "
                          "sending anyway")
        color = args.color & 0xFF
        if color == 255:
            color = int(atlas.MyStyleColor.RANDOM)
        if not 0 <= color <= 7:
            result.error = ("My Style colour must be 0..7 or 255 (random); "
                            "the bitmask has 8 grid positions")
            return
        # My Style colours only show on theme 23; select it first.
        theme_frame = build(session.model, 0x49,
                            bytes([0, atlas.LightingTheme.MY_STYLE]))
        session.send(theme_frame, "lighting theme 23 (my style)")
        result.sent(theme_frame, "lighting theme 23 (my style)")
        speed = {"slow": 1, "moderate": 0, "fast": 2}[args.speed]
        payload = bytes([4, speed, args.beat & 1, 1 << color])
        _simple(session, 0x49, payload,
                f"My Style colour {color} ({args.speed}, "
                f"beat {'on' if args.beat else 'off'})", result)
        return
    if action == "jellybean":
        if themes is not None and atlas.LightingTheme.JELLYBEAN not in themes:
            result.error = ("Jellybean is not supported by this speaker; "
                            f"supported themes: {_theme_summary(themes)}")
            return
        colors = _ensure_lighting_colors(session, wait=0.6).get(
            int(atlas.LightingTheme.JELLYBEAN))
        color = args.color & 0xFF
        if colors and color not in colors:
            result.error = (f"jellybean colour {color} is not supported; "
                            f"supported: {_color_summary(atlas.LightingTheme.JELLYBEAN, colors)}")
            return
        # Select the Jellybean theme first; its fragment is only shown for 26.
        _simple(session, 0x49, bytes([0, atlas.LightingTheme.JELLYBEAN]),
                "lighting theme 26 (jellybean)", result)
        speed = {"slow": 1, "moderate": 0, "fast": 2}[args.speed]
        payload = bytes([7, speed, args.beat & 1, color])
        _simple(session, 0x49, payload,
                f"jellybean colour {color} ({args.speed}, "
                f"beat {'on' if args.beat else 'off'})", result)
        return

    # The colour, brightness, party-strobe and candle commands address a
    # lighting mood.  The PL7 and other theme-only models do not answer the
    # mood query and ignore these writes; refuse instead of sending a no-op.
    mood_supported = _ensure_mood_support(session, wait=max(1.0, args.wait))
    if mood_supported is False:
        result.error = ("mood lighting is not supported by this speaker; "
                        f"supported themes: {_theme_summary(themes)}. "
                        "Use `lighting theme` or `lighting jellybean ...`.")
        return

    mood = args.mood & 0xFF
    mood_frame = build(session.model, 0x69,
                       bytes([atlas.Mood.CHANGE_MOOD, mood]))
    session.send(mood_frame, f"lighting mood {mood}")
    result.sent(mood_frame, f"lighting mood {mood}")

    if action == "mood":
        return
    if action == "brightness":
        payload = bytes([mood, atlas.Color.CHANGE_BRIGHTNESS, args.level & 0xFF])
        _simple(session, 0x6D, payload, f"lighting brightness {args.level}", result)
    elif action == "color":
        payload = bytes([mood, atlas.Color.CHANGE_COLOR_PICK,
                         atlas.ColorSet.MY_PICK, args.slot & 0xFF,
                         args.red & 0xFF, args.green & 0xFF, args.blue & 0xFF])
        _simple(session, 0x6D, payload,
                f"lighting colour {args.red},{args.green},{args.blue}", result)
        if args.brightness is not None:
            payload = bytes([mood, atlas.Color.CHANGE_BRIGHTNESS,
                             args.brightness & 0xFF])
            _simple(session, 0x6D, payload,
                    f"lighting brightness {args.brightness}", result)
    elif action == "party":
        payload = bytes([mood, atlas.Party.CHANGE_PARTY_STROBE_FEATURE_STATE,
                         args.state])
        _simple(session, 0x6E, payload, f"party strobe {args.state}", result)
    elif action == "candle":
        payload = bytes([mood, atlas.Candle.CHANGE_CANDLE_EFFECT_FEATURE_STATE,
                         args.state])
        _simple(session, 0x73, payload, f"candle effect {args.state}", result)

def act_dot(session: Session, args, result: Result, console: Console) -> None:
    if args.dot_action == "on":
        _simple(session, 0x75, bytes([atlas.Dot.CHANGE_DOT_ANIMATION_STATUS, 1]),
                "dot animation on", result)
    elif args.dot_action == "off":
        _simple(session, 0x75, bytes([atlas.Dot.CHANGE_DOT_ANIMATION_STATUS, 0]),
                "dot animation off", result)
    elif args.dot_action == "rotate":
        _simple(session, 0x7F, bytes([args.state]), f"dot rotate {args.state}", result)


def act_woofer(session: Session, args, result: Result, console: Console) -> None:
    payload = bytes([atlas.Woofer.EDIT_WOOFER_LIGHTING_MY_PICK_INFO,
                     args.type & 0xFF, args.index & 0xFF,
                     args.red & 0xFF, args.green & 0xFF, args.blue & 0xFF,
                     args.state])
    _simple(session, 0x76, payload, "woofer lighting edit", result)


def act_sound(session: Session, args, result: Result, console: Console) -> None:
    if args.sound_action == "mood":
        payload = bytes([atlas.Mood.CHANGE_MOOD, args.mood & 0xFF])
        _simple(session, 0x69, payload, f"mood {args.mood}", result)
    elif args.sound_action == "auto-dj":
        mode = {"off": 0, "shuffle": 1, "sequential": 2}[args.mode]
        payload = bytes([atlas.AutoDj.CHANGE_AUTO_DJ_STATE, mode])
        _simple(session, 0x68, payload, f"auto-DJ {args.mode}", result)


def act_one_touch(session: Session, args, result: Result, console: Console) -> None:
    payload = bytes([0]) if args.mode == 0 else bytes([1, 0, 0, 0, args.mode & 0xFF])
    frame = build(0x0D, 0x5A, payload)
    session.send(frame, f"one-touch {args.mode}")
    result.sent(frame, f"one-touch {args.mode}")


def act_sleep(session: Session, args, result: Result, console: Console) -> None:
    if not 0 <= args.minutes <= 255:
        result.error = "minutes must be 0..255 (0 turns the timer off)"
        return
    payload = b"\x00\x00" if args.minutes == 0 else bytes([1, args.minutes])
    frame = build(0x0D, 0x14, payload)
    note = "sleep timer off" if args.minutes == 0 else f"sleep timer {args.minutes} min"
    session.send(frame, note)
    result.sent(frame, note)


def act_dual_play(session: Session, args, result: Result, console: Console) -> None:
    if args.dual_action == "connect":
        payload = b"\x01\x01"
    else:
        payload = bytes([0, 1 if args.dual_action == "on" else 0])
    _simple(session, 0x48, payload, f"dual play {args.dual_action}", result)


def act_karaoke(session: Session, args, result: Result, console: Console) -> None:
    action = args.karaoke_action
    if action == "vocal":
        payload = bytes([0, args.value & 0xFF])
        _simple(session, 0x59, payload, f"karaoke vocal effect {args.value}", result)
    elif action == "pitch":
        _simple(session, 0x4E, bytes([args.value & 0xFF]),
                f"karaoke pitch {args.value}", result)
    elif action == "cancel":
        _simple(session, 0x51, bytes([args.state]), f"voice canceller {args.state}",
                result)
    elif action == "mic":
        _simple(session, 0x57, bytes([args.value & 0xFF]),
                f"karaoke mic volume {args.value}", result)
    elif action == "guitar":
        _simple(session, 0x79, bytes([args.value & 0xFF]),
                f"karaoke guitar volume {args.value}", result)
    elif action == "echo":
        _simple(session, 0x58, bytes([args.mode]), f"karaoke echo {args.mode}", result)


SETTINGS_ONOFF = {
    "beep": 0x06,
    "drc": 0x09,
    "tv-remote": 0x19,
    "auto-volume": 0x1C,
    "auto-power-management": 0x2D,
    "headphone-gain": 0x34,
    "auto-power-on": 0x35,
    "uac2": 0x37,
    "aux-out-gain": 0x39,
    "audio-guidance": 0x48,
}

SETTINGS_ENUM = {
    "led-display": (0x49, {"auto": 0, "off": 1, "on": 2}),
    "bt-auto-power-on": (0x5B, {"off": 0, "charging": 1, "always": 2}),
    "usb-stereo": (0x41, {"stereo": 1, "surround": 0}),
    "preset-sequence": (0x60, {"all": 0, "preset": 1}),
}


def act_settings(session: Session, args, result: Result, console: Console) -> None:
    name = args.setting
    values = args.values
    if name in SETTINGS_ONOFF or name in SETTINGS_ENUM or name == "av-sync":
        if len(values) != 1:
            result.error = f"usage: settings {name} <value>"
            return
        token = values[0]
    if name in SETTINGS_ONOFF:
        cmd = SETTINGS_ONOFF[name]
        try:
            value = on_off(token)
        except argparse.ArgumentTypeError as exc:
            result.error = str(exc)
            return
        note = f"{name} {'on' if value else 'off'}"
    elif name in SETTINGS_ENUM:
        cmd, mapping = SETTINGS_ENUM[name]
        if token not in mapping:
            result.error = f"{name}: choose from {', '.join(mapping)}"
            return
        value = mapping[token]
        note = f"{name} {token}"
    elif name == "av-sync":
        try:
            value = parse_int(token)
        except argparse.ArgumentTypeError as exc:
            result.error = str(exc)
            return
        if not 0 <= value <= 255:
            result.error = "av-sync must be 0..255 ms"
            return
        cmd, note = 0x1A, f"av-sync {value} ms"
    elif name == "toggle":
        if len(values) != 2:
            result.error = "usage: settings toggle <cmd> <0|1>"
            return
        try:
            cmd = byte(values[0])
            value = on_off(values[1])
        except argparse.ArgumentTypeError as exc:
            result.error = str(exc)
            return
        note = f"settings toggle 0x{cmd:02x} {value}"
    else:  # pragma: no cover - argparse restricts the choices
        result.error = f"unknown setting {name}"
        return
    frame = build(0x0D, cmd, bytes([value & 0xFF]))
    session.send(frame, note)
    result.sent(frame, note)


def act_healing(session: Session, args, result: Result, console: Console) -> None:
    payload = bytes([1, 1, args.red & 0xFF, args.green & 0xFF, args.blue & 0xFF])
    frame = build(0x0D, 0x47, payload)
    session.send(frame, f"healing colour {args.red},{args.green},{args.blue}")
    result.sent(frame, "healing colour")


def act_ultragear(session: Session, args, result: Result, console: Console) -> None:
    if args.ultragear_action == "color":
        payload = bytes([0, 1, 0, 1, args.red & 0xFF, args.green & 0xFF,
                         args.blue & 0xFF])
        _simple(session, 0x71, payload,
                f"ultragear colour {args.red},{args.green},{args.blue}", result)
    else:
        _simple(session, 0x71, bytes([0, 3, args.level & 0xFF]),
                f"ultragear brightness {args.level}", result)


def act_preset(session: Session, args, result: Result, console: Console) -> None:
    _simple(session, 0x3A, b"\x01\x01", "radio preset clear", result)


def act_firmware(session: Session, args, result: Result, console: Console) -> None:
    if args.firmware_action == "info":
        session.query()
        result.sent(build(0x00, 0x16), "query (controller)")
        result.sent(build(0x0D, 0x16), "query firmware")
        return
    result.error = ("firmware install is not enabled in this build; see PLAN.md M5 "
                    "and PROTOCOL.md firmware channel")


def act_send(session: Session, args, result: Result, console: Console) -> None:
    if args.cmd in RISKY_COMMANDS and not args.force:
        result.error = (f"refusing {RISKY_COMMANDS[args.cmd]} (cmd 0x{args.cmd:02x}); "
                        "use `raw` if you really mean it")
        return
    payload = hex_bytes("".join(args.payload or []))
    if (args.cmd, payload) in RISKY_PAYLOADS and not args.force:
        result.error = (f"refusing {RISKY_PAYLOADS[(args.cmd, payload)]}; "
                        "pass --force if you really mean it")
        return
    frame = build(args.major, args.cmd, payload)
    session.send(frame, f"send major 0x{args.major:02x} cmd 0x{args.cmd:02x}")
    result.sent(frame)


def act_raw(session: Session, args, result: Result, console: Console) -> None:
    data = hex_bytes("".join(args.hex))
    session.send(data, "raw")
    result.sent(data)


def act_decode(args, result: Result, console: Console) -> None:
    if args.capture:
        from xboom_capture import analyze
        raise SystemExit(analyze(args.capture, args.json, None, None, True))
    try:
        data = hex_bytes(" ".join(args.hex or []))
    except argparse.ArgumentTypeError as exc:
        result.error = str(exc)
        return
    frames, tail = parse_stream(data)
    if not frames:
        result.error = "no complete AT frame found"
        return
    if args.json:
        result.extra["decoded"] = [{
            "major": frame.model, "cmd": frame.cmd,
            "payload": hx(frame.payload), "raw": hx(frame.raw),
            "checksum_ok": frame.ok,
            "label": describe(frame),
        } for frame in frames]
        return
    for frame in frames:
        console.write(fmt(frame))
    if tail:
        console.write(f"trailing ({len(tail)} bytes): {hx(tail)}")


def act_capture(args, result: Result, console: Console) -> None:
    from xboom_capture import analyze
    raise SystemExit(analyze(args.file, args.json, None, None, True))


# ------------------------------------------------------------------ parser

def add_common(parser: argparse.ArgumentParser, suppress: bool = False) -> None:
    default = argparse.SUPPRESS if suppress else None
    flag_default = argparse.SUPPRESS if suppress else False
    parser.add_argument("--addr", default=default,
                        help="speaker MAC or name (default: auto-select from BlueZ)")
    parser.add_argument("--channel", type=int, default=default,
                        help="RFCOMM channel (default: probe 1,2,4,13 then scan)")
    parser.add_argument("--model", type=parse_int, default=default,
                        help=f"outgoing major byte (default {DEFAULT_MODEL})")
    parser.add_argument("--state", dest="volume_state", metavar="STATE",
                        type=parse_int, default=default,
                        help=f"state byte for volume frames (default 0x{DEFAULT_STATE:02x})")
    parser.add_argument("--vol-max", type=int, default=default,
                        help=f"highest level the model accepts (default {DEFAULT_VOL_MAX})")
    parser.add_argument("--timeout", type=float, default=default,
                        help="per-channel connect timeout in seconds (default 8)")
    parser.add_argument("--wait", type=float, default=default,
                        help="seconds to collect replies after sending (default 0.8)")
    parser.add_argument("--dry-run", action="store_true", default=flag_default,
                        help="print actions/frames; run and open no socket")
    parser.add_argument("--json", action="store_true", default=flag_default,
                        help="print one JSON object; human text goes to stderr")
    parser.add_argument("--no-keepalive", action="store_true", default=flag_default)
    parser.add_argument("--no-auth", action="store_true", default=flag_default)
    parser.add_argument("--pick", action="store_true", default=flag_default,
                        help="prompt for a device when several match")


def add_menu_argument(parser: argparse.ArgumentParser, *flags,
                      menu=None, hex_value: bool = False, prompt=None,
                      **kwargs):
    """Add an argument and attach picker metadata (never sent on the wire)."""
    action = parser.add_argument(*flags, **kwargs)
    if menu is not None:
        action.menu = menu
    if hex_value:
        action.hex_value = True
    if prompt:
        action.prompt = prompt
    return action


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="xboom", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Evidence levels per command: PROTOCOL.md. Plan: PLAN.md.")
    add_common(parser)
    sub = parser.add_subparsers(dest="op", metavar="COMMAND")

    common = argparse.ArgumentParser(add_help=False, argument_default=argparse.SUPPRESS)
    add_common(common, suppress=True)

    sub.add_parser("devices", parents=[common], help="list Bluetooth devices")
    p = sub.add_parser("status", parents=[common], help="show link and learned state")
    p.add_argument("--query", action="store_true", help="also query firmware/peer id (0x16)")
    p.add_argument("--state-block", action="store_true", help="also query the 0x03 state block")
    p.add_argument("--full", action="store_true",
                   help="query firmware, state, EQ, dual play and lighting")
    sub.add_parser("monitor", parents=[common], help="print inbound frames until Ctrl-C")
    sub.add_parser("query", parents=[common], help="ask for model/firmware (0x16)")

    p = sub.add_parser("volume", parents=[common], help="set or step the volume")
    level = add_menu_argument(p, "level", help="0..vol-max, N%%, up or down")
    level.volume_level = True
    p.add_argument("--base", type=int, help="baseline level for up/down")

    for name, text in (
        ("play", "play the host media player (MPRIS/PipeWire)"),
        ("pause", "pause the host media player (MPRIS/PipeWire)"),
        ("stop", "stop the host media player (MPRIS/PipeWire; pauses first)"),
    ):
        sub.add_parser(name, parents=[common], help=text)

    p = sub.add_parser("eq", parents=[common], help="equalizer")
    eq = p.add_subparsers(dest="eq_action", required=True)
    q = eq.add_parser("bands", parents=[common], help="user-EQ band levels")
    add_menu_argument(q, "first", type=byte, help="first band level 0..255")
    add_menu_argument(q, "second", type=byte, help="second band level 0..255")
    add_menu_argument(q, "third", type=byte, nargs="?",
                      help="optional third band level 0..255")
    q = eq.add_parser("preset", parents=[common], help="select an EQ preset ID")
    add_menu_argument(q, "preset", type=byte, menu=EQ_PRESET_MENU, prompt="preset",
                      help="raw preset ID (PL7: 0x02 Standard, 0x88 SOUND BOOST, "
                           "0x91 Custom)")
    q = eq.add_parser("enable", parents=[common], help="band enable bitmask")
    add_menu_argument(q, "mask", type=byte, help="band enable bitmask 0..255")
    eq.add_parser("reset", parents=[common], help="reset the user EQ preset (0x6b)")
    q = eq.add_parser("user", parents=[common],
                      help="4-byte edit or 69-byte preset (hex)")
    hex_action = add_menu_argument(q, "hex", nargs="+", hex_value=True,
                                   prompt="hex bytes (4 or 69 bytes)",
                                   help="4-byte edit or 69-byte preset, hex bytes")
    hex_action.hex_sizes = (4, 69)
    eq.add_parser("status", parents=[common], help="read the EQ state block (0x67)")

    p = sub.add_parser("dj", parents=[common], help="DJ mode")
    dj = p.add_subparsers(dest="dj_action", required=True)
    q = dj.add_parser("pad", parents=[common], help="toggle pad effects")
    add_menu_argument(q, "pad", type=byte, help="pad number 0..255")
    add_menu_argument(q, "mask", type=byte, help="effect bitmask 0..255")
    q = dj.add_parser("effect", parents=[common], help="set four pad effect values")
    add_menu_argument(q, "pad", type=byte, help="pad number 0..255")
    add_menu_argument(q, "values", type=byte, nargs=4,
                      prompt="effect value 0..255",
                      help="effect value 0..255")
    q = dj.add_parser("cue", parents=[common], help="cue point command")
    q.add_argument("cue_action", choices=("move", "set"), help="cue action")
    q.add_argument("side", choices=("left", "right"), help="deck side")
    q = dj.add_parser("jog", parents=[common], help="jog wheel angle")
    q.add_argument("side", choices=("left", "right"), help="deck side")
    add_menu_argument(q, "angle", type=signed16,
                      help="signed angle -32768..32767")
    q = dj.add_parser("params", parents=[common], help="pad parameter blob")
    add_menu_argument(q, "pad", type=byte, help="pad number 0..255")
    add_menu_argument(q, "values", nargs="+", hex_value=True, prompt="parameter hex",
                      help="parameter bytes as hex")
    q = dj.add_parser("toggle", parents=[common], help="DJ on/off toggle")
    add_menu_argument(q, "state", type=on_off, help="DJ state")

    p = sub.add_parser("lighting", parents=[common],
                       help="lighting (theme/jellybean; mood only if supported)",
                       epilog="The interactive menu connects first and lists "
                              "only the actions and values the speaker "
                              "advertises. One-shot commands re-check before "
                              "sending.")
    li = p.add_subparsers(dest="lighting_action", required=True)
    q = li.add_parser("theme", parents=[common],
                      help="LED theme/pattern; only themes advertised by the "
                           "speaker are accepted")
    add_menu_argument(q, "theme", type=lighting_theme, menu=LIGHTING_THEME_MENU,
                      prompt="lighting theme",
                      help="theme id: 0 off, 16 party, 17 firework, 18 space, "
                           "19 water, 20 forest, 21 cityglow, 22 rhythm, "
                           "23 my style, 26 jellybean")
    q.add_argument("--beat", type=on_off, default=None,
                   help="party/water/forest beat/flicker effect "
                        "(0x49 [3, on]); omit for no change")
    q = li.add_parser("brightness", parents=[common],
                      help="mood brightness 0..255 (device-dependent; not on "
                           "PL7 preset themes)")
    add_menu_argument(q, "level", type=byte, prompt="brightness 0..255",
                      help="brightness 0..255")
    q.add_argument("--mood", type=lighting_mood,
                   default=atlas.LightingMood.AMBIENT,
                   help="mood to address (default 1 ambient; 0 is off)")
    q = li.add_parser("color", parents=[common],
                      help="mood RGB colour (device-dependent; the PL7 has no "
                           "mood path, use theme or jellybean)")
    add_menu_argument(q, "red", type=byte, help="red 0..255")
    add_menu_argument(q, "green", type=byte, help="green 0..255")
    add_menu_argument(q, "blue", type=byte, help="blue 0..255")
    q.add_argument("--mood", type=lighting_mood,
                   default=atlas.LightingMood.AMBIENT,
                   help="mood to address (default 1 ambient; 0 is off)")
    q.add_argument("--slot", type=byte, default=0,
                   help="my-pick colour slot 0..255 (default 0)")
    q.add_argument("--brightness", type=byte, default=None,
                   help="also set brightness 0..255")
    q = li.add_parser("party", parents=[common],
                      help="mood party strobe on/off (device-dependent; not the "
                           "party theme)")
    add_menu_argument(q, "state", type=on_off, help="party strobe state")
    q.add_argument("--mood", type=lighting_mood,
                   default=atlas.LightingMood.PARTY,
                   help="mood to address (default 3 party)")
    q = li.add_parser("candle", parents=[common],
                      help="mood candle effect on/off (device-dependent)")
    add_menu_argument(q, "state", type=on_off, help="candle effect state")
    q.add_argument("--mood", type=lighting_mood,
                   default=atlas.LightingMood.AMBIENT,
                   help="mood to address (default 1 ambient)")
    q = li.add_parser("mood", parents=[common],
                      help="lighting mood: 0 off, 1 ambient, 2 nature, "
                           "3 party, 4 nature brightness (only if the speaker "
                           "answers the mood probe)")
    add_menu_argument(q, "mood", type=lighting_mood, menu=LIGHTING_MOOD_MENU,
                      prompt="lighting mood",
                      help="mood id 0..4 (0 = off)")
    q = li.add_parser("my-style", parents=[common],
                      help="My Style preset colour (only if theme 23 is "
                           "advertised; the PL7 does not advertise it)")
    add_menu_argument(q, "color", type=my_style_color, menu=MY_STYLE_MENU,
                      prompt="My Style colour",
                      help="grid position 0..7 (0 red, 1 yellow, 2 yellow-green, "
                           "3 green, 4 blue, 5 purple, 6 red-purple, 7 random) "
                           "or 255 for random")
    q.add_argument("--speed", choices=("slow", "moderate", "fast"),
                   default=None, help="animation speed (default moderate)")
    q.add_argument("--beat", type=on_off, default=None,
                   help="beat lighting on/off (default off)")
    q = li.add_parser("jellybean", parents=[common],
                      help="Jellybean colour, speed and beat lighting "
                           "(PL7-supported theme)")
    add_menu_argument(q, "color", type=jellybean_color, menu=JELLYBEAN_MENU,
                      prompt="jellybean colour",
                      help="colour id (PL7: 20 watermelon, 21 very blue, "
                           "22 sour lemon, 23 bubblegum, 24 very cherry, "
                           "25 blended)")
    q.add_argument("--speed", choices=("slow", "moderate", "fast"),
                   default=None, help="animation speed (default moderate)")
    q.add_argument("--beat", type=on_off, default=None,
                   help="beat lighting on/off (default off)")
    li.add_parser("supported", parents=[common],
                  help="query the themes/colours this speaker advertises")

    p = sub.add_parser("dot", parents=[common], help="dot animation")
    dot = p.add_subparsers(dest="dot_action", required=True)
    dot.add_parser("on", parents=[common], help="enable dot animation")
    dot.add_parser("off", parents=[common], help="disable dot animation")
    q = dot.add_parser("rotate", parents=[common], help="dot rotation on/off")
    add_menu_argument(q, "state", type=on_off, help="rotation state")

    p = sub.add_parser("woofer", parents=[common], help="woofer lighting")
    wo = p.add_subparsers(dest="woofer_action", required=True)
    q = wo.add_parser("edit", parents=[common], help="edit my-pick woofer lighting")
    add_menu_argument(q, "type", type=byte, help="woofer lighting type 0..255")
    add_menu_argument(q, "index", type=byte, help="my-pick index 0..255")
    add_menu_argument(q, "red", type=byte, help="red 0..255")
    add_menu_argument(q, "green", type=byte, help="green 0..255")
    add_menu_argument(q, "blue", type=byte, help="blue 0..255")
    add_menu_argument(q, "state", type=on_off, help="lighting state")

    p = sub.add_parser("sound", parents=[common], help="mood and auto-DJ")
    so = p.add_subparsers(dest="sound_action", required=True)
    q = so.add_parser("mood", parents=[common], help="set the sound mood")
    add_menu_argument(q, "mood", type=byte,
                      help="mood value 0..255 (model-specific)")
    q = so.add_parser("auto-dj", parents=[common], help="auto-DJ mode")
    add_menu_argument(
        q, "mode", choices=("off", "shuffle", "sequential"),
        menu=[("off", "off (0)"), ("shuffle", "shuffle (1)"),
              ("sequential", "sequential (2)")],
        help="auto-DJ play mode")

    q = sub.add_parser("one-touch", parents=[common], help="one-touch mode")
    add_menu_argument(q, "mode", type=byte, prompt="one-touch mode 0..255",
                      help="mode 0..255 (0 sends the one-byte off form)")
    q = sub.add_parser("sleep", parents=[common], help="sleep timer")
    add_menu_argument(q, "minutes", type=ranged_int(0, 255, "0..255"),
                      prompt="minutes (0 = off)",
                      help="minutes 0..255 (0 turns the timer off)")
    q = sub.add_parser("healing", parents=[common], help="healing-therapy colour")
    add_menu_argument(q, "red", type=byte, help="red 0..255")
    add_menu_argument(q, "green", type=byte, help="green 0..255")
    add_menu_argument(q, "blue", type=byte, help="blue 0..255")
    p = sub.add_parser("dual-play", parents=[common], help="dual play / twin mode")
    add_menu_argument(
        p, "dual_action", choices=("on", "off", "connect"),
        menu=[("on", "on ([0,1])"), ("off", "off ([0,0])"),
              ("connect", "connect ([1,1])")],
        help="dual-play action")

    p = sub.add_parser("karaoke", parents=[common], help="karaoke")
    ka = p.add_subparsers(dest="karaoke_action", required=True)
    q = ka.add_parser("vocal", parents=[common], help="vocal effect")
    add_menu_argument(q, "value", type=byte, help="vocal effect 0..255")
    q = ka.add_parser("pitch", parents=[common], help="pitch level")
    add_menu_argument(q, "value", type=byte, help="pitch level 0..255")
    q = ka.add_parser("mic", parents=[common], help="microphone volume")
    add_menu_argument(q, "value", type=byte, help="microphone level 0..255")
    q = ka.add_parser("guitar", parents=[common], help="guitar volume")
    add_menu_argument(q, "value", type=byte, help="guitar level 0..255")
    q = ka.add_parser("cancel", parents=[common], help="voice canceller on/off")
    add_menu_argument(q, "state", type=on_off, help="voice canceller state")
    q = ka.add_parser("echo", parents=[common], help="echo mode 0..2")
    add_menu_argument(q, "mode", type=parse_int, choices=(0, 1, 2),
                      help="echo mode")

    p = sub.add_parser("settings", parents=[common],
                       help="device settings on the hardcoded major-13 channel")
    names = ("beep", "drc", "tv-remote", "auto-volume",
             "auto-power-management", "headphone-gain", "auto-power-on",
             "uac2", "aux-out-gain", "audio-guidance",
             "led-display", "bt-auto-power-on", "usb-stereo",
             "preset-sequence", "av-sync", "toggle")
    add_menu_argument(
        p, "setting", choices=names,
        menu=[(name, SETTING_LABELS.get(name, name)) for name in names],
        prompt="setting", help="setting name")
    p.add_argument("values", nargs="*",
                   help="on/off, a number, or the named value; "
                        "`toggle` takes <cmd> <0|1>")
    p = sub.add_parser("ultragear", parents=[common], help="ultragear lighting")
    ug = p.add_subparsers(dest="ultragear_action", required=True)
    q = ug.add_parser("color", parents=[common], help="RGB colour")
    add_menu_argument(q, "red", type=byte, help="red 0..255")
    add_menu_argument(q, "green", type=byte, help="green 0..255")
    add_menu_argument(q, "blue", type=byte, help="blue 0..255")
    q = ug.add_parser("brightness", parents=[common], help="brightness 0..255")
    add_menu_argument(q, "level", type=byte, help="brightness 0..255")
    p = sub.add_parser("preset", parents=[common], help="radio preset actions")
    p.add_argument("preset_action", choices=("clear",), help="preset action")

    p = sub.add_parser("firmware", parents=[common], help="firmware information")
    p.add_argument("firmware_action", choices=("info",), help="firmware action")

    p = sub.add_parser("send", parents=[common], help="one frame: major cmd [hex payload]")
    add_menu_argument(p, "major", type=byte, prompt="major byte 0..255",
                      help="major byte 0..255")
    add_menu_argument(p, "cmd", type=byte, prompt="command byte 0..255",
                      help="command byte 0..255")
    p.add_argument("payload", nargs="*", default=[],
                   help="optional payload bytes as hex")
    p.add_argument("--force", action="store_true", help="allow risky commands")
    p = sub.add_parser("raw", parents=[common], help="arbitrary bytes, no framing")
    add_menu_argument(p, "hex", nargs="+", hex_value=True, prompt="hex bytes",
                      help="bytes as hex")
    p = sub.add_parser("decode", parents=[common], help="parse hex locally")
    add_menu_argument(p, "hex", nargs="*", default=[], hex_value=True,
                      prompt="hex bytes", help="hex bytes to parse")
    p.add_argument("--capture", metavar="FILE", help="decode a btsnoop capture")
    p = sub.add_parser("capture", parents=[common], help="analyse a btsnoop capture")
    add_menu_argument(p, "file", prompt="file", help="btsnoop capture file")
    return parser


# ------------------------------------------------------------------ interactive

class Cancelled(Exception):
    """The user left a prompt blank or sent EOF."""


class Interrupted(Exception):
    """Ctrl-C at a prompt."""


class Prompter:
    """Write prompts to the CLI stream and read one answer.

    `ask` is injectable so tests can drive the menus without a terminal.
    """

    def __init__(self, console: Console, ask=None) -> None:
        self.console = console
        self._ask = ask

    def ask(self, prompt: str) -> str:
        try:
            if self._ask is None:
                line = input(prompt)
            else:
                self.console.stream.write(prompt)
                self.console.stream.flush()
                line = self._ask(prompt)
        except EOFError as exc:
            self.console.write("")
            raise Cancelled from exc
        except KeyboardInterrupt as exc:
            self.console.write("")
            raise Interrupted from exc
        if line is None:
            raise Cancelled
        return str(line).strip()


def _is_subparsers(action) -> bool:
    return isinstance(action, argparse._SubParsersAction)


def _subparsers(parser: argparse.ArgumentParser):
    for action in parser._actions:
        if _is_subparsers(action):
            return action
    return None


def _group_label(action) -> str:
    if action.dest == "op":
        return "command"
    return action.dest.replace("_", " ")


def _argument_label(action) -> str:
    text = getattr(action, "prompt", None) or (action.help or "").strip()
    if text and text is not argparse.SUPPRESS:
        return text.rstrip(".").replace("%%", "%")
    return action.dest.replace("_", " ")


def _show_menu(prompter: Prompter, title: str, rows) -> None:
    prompter.console.write("")
    prompter.console.write(title)
    width = max((len(key) for key, _label, _hint in rows), default=1)
    for key, label, hint in rows:
        line = f"  {key:>{width}}  {label}"
        if hint:
            line += f"  {hint}"
        prompter.console.write(line.rstrip())


def _relax(parser: argparse.ArgumentParser) -> None:
    """Make required pieces optional so the picker can fill them in.

    Only the interactive parser is mutated; the strict parser keeps argparse's
    normal usage errors for scripts, CI and `--json`.
    """
    for action in parser._actions:
        if _is_subparsers(action):
            action.required = False
            for child in action.choices.values():
                _relax(child)
        elif not action.option_strings:
            original = action.nargs
            if original is None:
                action._xboom_required = True
                action.nargs = "?"
            elif original == "+":
                action._xboom_required = True
                action.nargs = "*"
            elif isinstance(original, int):
                action._xboom_required = original
                action.nargs = "*"


def _lighting_action_entries(caps: dict | None):
    """Expose the app's Lighting Effect list directly, filtered by capability."""
    if not caps:
        return None
    themes = caps.get("themes")
    if themes is None:
        return None
    entries: list[tuple[str, int | None, str, str]] = []
    current = caps.get("current_theme")
    for theme in themes:
        suffix = " (current)" if theme == current else ""
        if theme == int(atlas.LightingTheme.JELLYBEAN):
            entries.append(("jellybean", theme, "jellybean" + suffix,
                            "colour, speed, beat"))
        elif theme == int(atlas.LightingTheme.MY_STYLE):
            entries.append(("my-style", theme, "my style" + suffix,
                            "colour, speed, beat"))
        else:
            entries.append(("theme", theme,
                            lighting_name(atlas.LightingTheme, theme) + suffix,
                            ""))
    if caps.get("mood"):
        entries.extend([
            ("color", None, "mood colour", "RGB"),
            ("brightness", None, "mood brightness", "0..255"),
            ("party", None, "mood party strobe", "on/off"),
            ("candle", None, "mood candle", "on/off"),
            ("mood", None, "mood selector", "0..4"),
        ])
    entries.append(("supported", None, "supported",
                    "query the speaker's lists"))
    return entries


def _prompt_lighting_action(caps: dict, prompter: Prompter):
    entries = _lighting_action_entries(caps)
    if not entries:
        return None
    rows = [(str(index), label, hint)
            for index, (_kind, _theme, label, hint)
            in enumerate(entries, 1)]
    rows.append(("0", "cancel", ""))
    _show_menu(prompter, "lighting effect", rows)
    while True:
        text = prompter.ask(
            f"lighting effect [1-{len(entries)}, 0=cancel] "
            "(blank cancels): ")
        if not text or text == "0":
            raise Cancelled
        if text.isdigit() and 1 <= int(text) <= len(entries):
            kind, theme, _label, _hint = entries[int(text) - 1]
            return kind, theme
        low = text.lower().replace("_", " ").replace("-", " ")
        for kind, theme, label, _hint in entries:
            names = {kind, label.lower(),
                     label.split(" (current)", 1)[0].lower()}
            if theme is not None:
                names.add(str(theme))
            if low in names:
                return kind, theme
        prompter.console.write(
            "pick 1-" + str(len(entries)) + ", 0 to cancel, or one of: "
            + ", ".join(label for _kind, _theme, label, _hint in entries))


def _prompt_subcommand(action, prompter: Prompter,
                       allowed: set[str] | None = None) -> str:
    names = [name for name in action.choices
             if allowed is None or name in allowed]
    if not names:
        names = list(action.choices)
    label = _group_label(action)
    helps = {choice.dest: (choice.help or "")
             for choice in getattr(action, "_choices_actions", [])}
    rows = [(str(index), name, helps.get(name, ""))
            for index, name in enumerate(names, 1)]
    rows.append(("0", "cancel", ""))
    _show_menu(prompter, label, rows)
    while True:
        text = prompter.ask(
            f"{label} [1-{len(names)}, 0=cancel] (blank cancels): ")
        if not text:
            raise Cancelled
        if text == "0":
            raise Cancelled
        if text.isdigit() and 1 <= int(text) <= len(names):
            return names[int(text) - 1]
        low = text.lower()
        for name in names:
            if low == name.lower():
                return name
        prompter.console.write(
            f"pick 1-{len(names)}, 0 to cancel, or one of: "
            f"{', '.join(names)}")


def _typed(action, text: str):
    if action.type is None:
        return text
    try:
        return action.type(text)
    except (argparse.ArgumentTypeError, ValueError) as exc:
        raise ValueError(str(exc)) from exc


def _match_choice(action, text: str):
    """Match a typed value against argparse choices, including hex ints."""
    low = text.lower()
    for choice in action.choices:
        if isinstance(choice, str):
            if low == choice.lower():
                return choice, True
        elif text == str(choice):
            return choice, True
    try:
        number = parse_int(text)
    except argparse.ArgumentTypeError:
        return None, False
    if number in action.choices:
        return number, True
    return None, False


def _label_matches(text: str, label: str) -> bool:
    low = text.lower()
    full = str(label).lower()
    return low == full or low == full.split(" (", 1)[0]


def _value_menu(action, menu=None):
    """Return ((value, label), ...), key mode ("raw" or "index")."""
    if menu is None:
        menu = getattr(action, "menu", None)
    if menu is not None:
        entries = list(menu)
        mode = "raw" if entries and all(isinstance(value, int)
                                        for value, _ in entries) else "index"
        return entries, mode
    if action.type is on_off:
        return list(ON_OFF_MENU), "raw"
    choices = action.choices
    if choices and not isinstance(choices, dict):
        entries = [(choice, str(choice)) for choice in choices]
        mode = "raw" if entries and all(isinstance(value, int)
                                        for value, _ in entries) else "index"
        return entries, mode
    return [], ""


def _prompt_value(action, prompter: Prompter, label: str | None = None,
                  menu=None):
    label = label or _argument_label(action)
    entries, mode = _value_menu(action, menu=menu)
    if entries:
        rows = []
        for index, (value, text) in enumerate(entries, 1):
            key = str(value) if mode == "raw" else str(index)
            rows.append((key, str(text), ""))
        if mode == "index":
            rows.append(("0", "cancel", ""))
        _show_menu(prompter, label, rows)
        if mode == "index":
            keys = f"1-{len(entries)}, 0=cancel"
        else:
            keys = "/".join(key for key, _label, _hint in rows)
        prompt = f"{label} [{keys}] (blank cancels): "
    else:
        prompt = f"{label} (blank cancels): "

    while True:
        text = prompter.ask(prompt)
        if not text:
            raise Cancelled
        # Validate locally so a typo cannot connect the speaker first.
        if getattr(action, "hex_value", False):
            try:
                data = hex_bytes(text)
            except argparse.ArgumentTypeError as exc:
                prompter.console.write(str(exc))
                continue
            sizes = getattr(action, "hex_sizes", None)
            if sizes and len(data) not in sizes:
                prompter.console.write(
                    f"expected {' or '.join(str(size) for size in sizes)} bytes, "
                    f"got {len(data)}")
                continue
            return text
        if getattr(action, "volume_level", False):
            low = text.lower()
            valid = low in ("up", "+", "down", "-")
            if not valid and low.endswith("%"):
                try:
                    valid = math.isfinite(float(low[:-1]))
                except ValueError:
                    pass
            if not valid:
                try:
                    parse_int(text)
                    valid = True
                except argparse.ArgumentTypeError:
                    pass
            if not valid:
                prompter.console.write(
                    "expected 0..vol-max, N%, up or down")
                continue
            return text
        if entries:
            low = text.lower()
            for value, entry_label in entries:
                if low == str(value).lower() or _label_matches(text, entry_label):
                    return value
            if mode == "index":
                if text == "0":
                    raise Cancelled
                if text.isdigit() and 1 <= int(text) <= len(entries):
                    return entries[int(text) - 1][0]
            elif not action.choices and action.type in (byte, parse_int, int,
                                                        on_off, lighting_theme,
                                                        lighting_mood):
                # Open numeric menus (lighting theme/mood, EQ preset) still accept
                # an unlisted raw byte; argparse choices stay exhaustive.
                try:
                    return _typed(action, text)
                except ValueError as exc:
                    prompter.console.write(str(exc))
                    continue
            choices_text = ", ".join(str(value) for value, _label in entries)
            if mode == "index":
                prompter.console.write(
                    f"pick 1-{len(entries)}, 0 to cancel, or one of: "
                    f"{choices_text}")
            else:
                prompter.console.write(f"pick one of: {choices_text}")
            continue
        if action.choices:
            value, matched = _match_choice(action, text)
            if matched:
                return value
            prompter.console.write(
                "choose from: " + ", ".join(map(str, action.choices)))
            continue
        try:
            return _typed(action, text)
        except ValueError as exc:
            prompter.console.write(str(exc))
            continue


def _apply_defaults(parser: argparse.ArgumentParser, args) -> None:
    """Apply defaults for a parser the wizard selected after parsing.

    Leaf parsers own options such as `--mood` and `--brightness`; argparse never
    ran those parsers when the action came from a menu.
    """
    for action in parser._actions:
        if _is_subparsers(action):
            continue
        if hasattr(args, action.dest):
            continue
        if action.default is not argparse.SUPPRESS:
            setattr(args, action.dest, action.default)


def _lighting_value_menu(args, action):
    """Filter the theme/colour picker to the values the speaker advertises."""
    caps = getattr(args, "_lighting_caps", None)
    if not caps or getattr(args, "op", None) != "lighting":
        return None
    if action.dest == "theme":
        themes = caps.get("themes")
        menu = getattr(action, "menu", None)
        if themes and menu:
            by_value = {entry[0]: entry for entry in menu}
            current = caps.get("current_theme")
            filtered = tuple(
                (value, by_value[value][1]
                 + (" (current)" if value == current else ""))
                for value in themes if value in by_value)
            return filtered or None
    if (action.dest == "color"
            and getattr(args, "lighting_action", None) == "jellybean"):
        colors = caps.get("colors", {}).get(
            int(atlas.LightingTheme.JELLYBEAN))
        menu = getattr(action, "menu", None)
        if colors and menu:
            jellybean = caps.get("jellybean")
            current_color = jellybean[2] if jellybean else None
            filtered = tuple(
                (value, label + (" (current)" if value == current_color else ""))
                for value, label in menu if value in colors)
            return filtered or None
    return None


def _fill(action, args, prompter: Prompter) -> None:
    required = getattr(action, "_xboom_required", False)
    if not required:
        return
    value = getattr(args, action.dest, None)
    menu = _lighting_value_menu(args, action)
    if type(required) is int:
        items = list(value or [])
        while len(items) < required:
            label = f"{_argument_label(action)} ({len(items) + 1}/{required})"
            items.append(_prompt_value(action, prompter, label, menu=menu))
        setattr(args, action.dest, items)
        return
    if action.nargs == "*":          # originally nargs="+"
        items = list(value or [])
        if not items:
            items.append(_prompt_value(action, prompter, menu=menu))
        setattr(args, action.dest, items)
        return
    if value is None:
        setattr(args, action.dest, _prompt_value(action, prompter, menu=menu))


def _pick_menu(entries, title: str, prompter: Prompter):
    """Pick a raw keyed value (0/1, enum values); no free-form fallback."""
    rows = [(str(value), label, "") for value, label in entries]
    _show_menu(prompter, title, rows)
    keys = "/".join(key for key, _label, _hint in rows)
    while True:
        text = prompter.ask(f"{title} [{keys}] (blank cancels): ")
        if not text:
            raise Cancelled
        low = text.lower()
        for value, label in entries:
            if low == str(value).lower() or _label_matches(text, label):
                return value
        prompter.console.write(
            "pick one of: " + ", ".join(str(value) for value, _label in entries))


def _pick_menu_default(entries, title: str, default, prompter: Prompter,
                       default_label: str | None = None):
    """Pick a keyed value with Enter meaning the supplied default.

    `default=None` means Enter skips the optional setting.
    """
    rows = [(str(value), label, "") for value, label in entries]
    _show_menu(prompter, title, rows)
    keys = "/".join(key for key, _label, _hint in rows)
    if default_label is None:
        default_label = "skip" if default is None else str(default)
    while True:
        text = prompter.ask(f"{title} [{keys}] (Enter={default_label}): ")
        if not text:
            return default
        low = text.lower()
        for value, label in entries:
            if low == str(value).lower() or _label_matches(text, label):
                return value
        prompter.console.write(
            "pick one of: " + ", ".join(str(value) for value, _label in entries))


def _ask_int(label: str, low: int, high: int, prompter: Prompter) -> int:
    while True:
        text = prompter.ask(f"{label} [{low}-{high}] (blank cancels): ")
        if not text:
            raise Cancelled
        try:
            value = parse_int(text)
        except argparse.ArgumentTypeError as exc:
            prompter.console.write(str(exc))
            continue
        if low <= value <= high:
            return value
        prompter.console.write(f"expected {low}..{high}")


def _fill_settings(args, prompter: Prompter) -> None:
    name = args.setting
    values = list(getattr(args, "values", None) or [])
    if name in SETTINGS_ONOFF:
        if not values:
            value = _pick_menu(list(ON_OFF_MENU), f"{name} (on/off)", prompter)
            values.append("on" if value else "off")
    elif name in SETTINGS_ENUM:
        if not values:
            _cmd, mapping = SETTINGS_ENUM[name]
            entries = sorted((value, token) for token, value in mapping.items())
            value = _pick_menu(entries, f"{name} value", prompter)
            token = next(token for token, number in mapping.items()
                         if number == value)
            values.append(token)
    elif name == "av-sync":
        if not values:
            values.append(str(_ask_int("A/V sync milliseconds", 0, 255, prompter)))
    elif name == "toggle":
        if len(values) < 1:
            values.append(f"0x{_ask_int('command byte', 0, 255, prompter):02x}")
        if len(values) < 2:
            value = _pick_menu(list(ON_OFF_MENU), "toggle value", prompter)
            values.append("1" if value else "0")
    args.values = values


def _fill_lighting_extra(args, prompter: Prompter) -> None:
    """Prompt for controls the original lighting screens expose."""
    caps = getattr(args, "_lighting_caps", None)
    if not caps:
        return
    action = getattr(args, "lighting_action", None)
    themes = caps.get("themes")
    if action == "jellybean" and themes is not None and (
            atlas.LightingTheme.JELLYBEAN not in themes):
        return
    if action == "my-style" and themes is not None and (
            atlas.LightingTheme.MY_STYLE not in themes):
        return
    if action in ("jellybean", "my-style"):
        current = caps.get("jellybean") if action == "jellybean" else None
        speed_default = "moderate"
        beat_default = 0
        if current is not None:
            speed_default = {1: "slow", 0: "moderate",
                             2: "fast"}.get(current[0], "moderate")
            beat_default = 1 if current[1] else 0
        if getattr(args, "speed", None) is None:
            args.speed = _pick_menu_default(
                LIGHTING_SPEED_MENU, "speed", speed_default, prompter)
        if getattr(args, "beat", None) is None:
            args.beat = _pick_menu_default(
                ON_OFF_MENU, "BEAT LIGHTING", beat_default, prompter,
                "on" if beat_default else "off")
    elif action == "theme":
        theme = getattr(args, "theme", None)
        if (theme in (16, 17, 18, 19, 20)
                and (themes is None or theme in themes)
                and getattr(args, "beat", None) is None):
            args.beat = _pick_menu_default(
                ON_OFF_MENU, "beat/flicker effect", None, prompter)


def _complete(parser: argparse.ArgumentParser, args, prompter: Prompter) -> None:
    """Fill omitted sub-commands and required positionals from menus."""
    if (getattr(args, "op", None) == "lighting"
            and getattr(args, "_lighting_caps", None) is None):
        _preflight_lighting(args, prompter.console)
    current = parser
    while True:
        action = _subparsers(current)
        if action is None:
            break
        choice = getattr(args, action.dest, None)
        if choice is None:
            caps = getattr(args, "_lighting_caps", None)
            if action.dest == "lighting_action" and caps:
                picked = _prompt_lighting_action(caps, prompter)
                if picked is not None:
                    choice, theme = picked
                    setattr(args, action.dest, choice)
                    if theme is not None:
                        setattr(args, "theme", theme)
            if choice is None:
                allowed = None
                if action.dest == "lighting_action":
                    allowed = _lighting_action_names(caps)
                choice = _prompt_subcommand(action, prompter, allowed=allowed)
                setattr(args, action.dest, choice)
        current = action.choices[choice]
        _apply_defaults(current, args)
        if (getattr(args, "op", None) == "lighting"
                and getattr(args, "_lighting_caps", None) is None):
            _preflight_lighting(args, prompter.console)

    for action in current._actions:
        if action.option_strings or _is_subparsers(action):
            continue
        _fill(action, args, prompter)

    if getattr(args, "op", None) == "lighting":
        _fill_lighting_extra(args, prompter)
    if getattr(args, "op", None) == "settings":
        _fill_settings(args, prompter)
    if (getattr(args, "op", None) == "decode"
            and not getattr(args, "capture", None)
            and not getattr(args, "hex", None)):
        action = next(action for action in current._actions
                      if action.dest == "hex")
        args.hex = [_prompt_value(action, prompter)]


# ------------------------------------------------------------------ dispatch

TRANSPORT_ACTIONS = {"play", "pause", "stop"}

ACTIONS = {
    "query": act_query,
    "volume": act_volume,
    "eq": act_eq,
    "dj": act_dj,
    "lighting": act_lighting,
    "dot": act_dot,
    "woofer": act_woofer,
    "sound": act_sound,
    "one-touch": act_one_touch,
    "sleep": act_sleep,
    "healing": act_healing,
    "settings": act_settings,
    "dual-play": act_dual_play,
    "karaoke": act_karaoke,
    "ultragear": act_ultragear,
    "preset": act_preset,
    "firmware": act_firmware,
    "send": act_send,
    "raw": act_raw,
    "status": act_status,
}
NO_SESSION = {"devices", "decode", "capture"}


def _session(args, console: Console, collector: Collector) -> Session | None:
    if args.op in NO_SESSION:
        return None
    pre = getattr(args, "_pre_session", None)
    if pre is not None and not pre.closed:
        pre.on_frame = collector
        pre.console = console
        return pre
    if args.op == "monitor":
        session = Session(resolve_addr(args, console), args.channel, False,
                          model=args.model, state=args.volume_state,
                          vol_max=args.vol_max,
                          timeout=args.timeout, console=console,
                          keepalive=not args.no_keepalive, auth=not args.no_auth,
                          on_frame=collector)
        session.monitor = True
        session.show_keepalive = True
        return session
    addr = (resolve_addr(args, console) if not args.dry_run
            else (args.addr or "00:00:00:00:00:00"))
    return Session(addr.upper(), args.channel, args.dry_run,
                   model=args.model, state=args.volume_state,
                   vol_max=args.vol_max,
                   timeout=args.timeout, console=console,
                   keepalive=not args.no_keepalive, auth=not args.no_auth,
                   on_frame=collector)


def _close_pre_session(args) -> None:
    pre = getattr(args, "_pre_session", None)
    if pre is not None:
        pre.close()
        args._pre_session = None


def main(argv=None, *, ask=None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    wants_help = any(arg in ("-h", "--help") for arg in raw)
    interactive = (not wants_help and "--json" not in raw
                   and (ask is not None
                        or (sys.stdin.isatty() and sys.stdout.isatty())))
    parser = build_parser()
    if interactive:
        _relax(parser)
    args = parser.parse_args(raw)

    args.model = (DEFAULT_MODEL if args.model is None else args.model) & 0xFF
    args.volume_state = (DEFAULT_STATE if args.volume_state is None
                         else args.volume_state) & 0xFF
    args.vol_max = DEFAULT_VOL_MAX if args.vol_max is None else args.vol_max
    args.timeout = 8.0 if args.timeout is None else args.timeout
    args.wait = 0.8 if args.wait is None else max(0.0, args.wait)

    if not args.op and not interactive:
        build_parser().print_help()
        return 2

    console = Console(sys.stderr if args.json else sys.stdout)
    if not 1 <= args.vol_max <= 255:
        console.write("--vol-max must be 1..255")
        return 2
    if interactive:
        try:
            _complete(parser, args, Prompter(console, ask))
        except Cancelled:
            _close_pre_session(args)
            console.write("cancelled; no action sent")
            return 2
        except (Interrupted, KeyboardInterrupt):
            _close_pre_session(args)
            return 130

    if getattr(args, "op", None) == "lighting":
        action = getattr(args, "lighting_action", None)
        if action in ("jellybean", "my-style"):
            if getattr(args, "speed", None) is None:
                args.speed = "moderate"
            if getattr(args, "beat", None) is None:
                args.beat = 0

    if not args.op:  # pragma: no cover - the picker always sets a command
        build_parser().print_help()
        return 2

    collector = Collector()
    result = Result(args.op)
    result.dry = bool(args.dry_run)

    if args.op == "devices":
        return _devices(console, args)
    if args.op == "decode":
        if not args.capture and not args.hex:
            console.write("usage: xboom decode <hex> | --capture FILE")
            return 2
        act_decode(args, result, console)
        _emit(result, None, collector.frames, args, console)
        return 0 if result.error is None else 2
    if args.op == "capture":
        act_capture(args, result, console)
        return 0
    if args.op in TRANSPORT_ACTIONS:
        return run_transport(args, result, console)
    if args.op == "monitor" and args.dry_run:
        console.write("monitor needs a socket; drop --dry-run")
        return 2

    try:
        session = _session(args, console, collector)
    except (KeyboardInterrupt, EOFError):
        return 130
    try:
        # The interactive lighting preflight already opened this session.
        if session.sock is None:
            session.open()
        if not args.dry_run:
            xboom_devices.remember(session.addr)
    except ConnectError as exc:
        result.error = str(exc)
        console.write(str(exc))
        console.write("hint: the speaker usually allows one SPP client; "
                      "disconnect the phone/app first")
        return 1
    except OSError as exc:
        result.error = f"connect failed: {exc}"
        console.write(result.error)
        return 1

    try:
        if args.op == "monitor":
            console.write("monitor mode: Ctrl-C to stop; only keepalive/auth are sent")
            while not session.closed:
                time.sleep(0.2)
            return 0
        ACTIONS[args.op](session, args, result, console)
        if session.sock is not None and args.wait:
            time.sleep(args.wait)
    except KeyboardInterrupt:
        return 130
    finally:
        session.close()

    _emit(result, session, collector.frames, args, console)
    return 0 if result.error is None else 2


def _manual_reply(frame) -> bool:
    """Automatic traffic is not a reply to the command the user asked for."""
    keepalive = (frame.cmd == 0x0B and frame.model == 0x00
                 and frame.payload == b"\x07")
    app_connect = frame.cmd == 0x14 and frame.model == 0x00
    return not (keepalive or app_connect)


def _emit(result: Result, session: Session | None, replies: list,
          args, console: Console) -> None:
    if result.error:
        console.write(result.error)
    if args.json:
        print(json.dumps(result.as_json(session, replies), indent=2))
        return
    if session is not None:
        shown = [frame for frame in replies if _manual_reply(frame)][:20]
        for frame in shown:
            console.write(f"rx {fmt(frame, raw=False, inbound=True)}")
        console.write(f"closed (rx={session.rx_count} tx={session.tx_count})")


if __name__ == "__main__":
    raise SystemExit(main())
