#!/usr/bin/env python3
"""Menu-driven raw control for LG XBOOM speakers over Bluetooth SPP (RFCOMM).

Protocol reconstruction: PROTOCOL.md. Analysis: REPORT.md.

Start-up only connects, answers the speaker's App Connect frame (0x14) if it
arrives, and sends the same 3 s keepalive (0x0B) the LG app sends. Everything
that affects the speaker is something you pick in the menu.

Usage:
  ./xboom.py                                  # auto-select the speaker, open the menu
  ./xboom devices                             # list BlueZ devices, ranked
  ./xboom.py --addr 54:15:89:22:C5:D9         # explicit MAC
  ./xboom.py --dry-run                        # menu without a socket; frames are printed
  ./xboom.py monitor                          # connect, print frames, send no commands
  ./xboom.py --decode "41 54 07 16 03 00 0a 05 ee"
  ./xboom.py --list-devices

At any prompt: type a menu number, or a command from `help`. Enter goes back
inside a submenu; `0` quits from the main menu.
"""
from __future__ import annotations

import argparse
import os
import sys
import threading
import time

try:  # line editing and history are nice-to-have, not required
    import readline
except ImportError:  # pragma: no cover - non-standard interpreters
    readline = None

from xboom_link import ConnectError
from xboom_proto import (
    COMMANDS,
    RISKY_COMMANDS,
    build,
    fmt,
    hx,
    parse_stream,
)
import xboom_devices
import xboom_media
from xboom_session import Session

MODEL = 7                  # major byte the LG-PL7 accepted
STATE_BYTE = 0x1E          # volume state byte observed on the LG-PL7
MAX_VOLUME = 30            # LG-PL7 level range; use --vol-max for other models
HISTORY_FILE = os.environ.get(
    "XBOOM_HISTORY", os.path.expanduser("~/.xboom_history"))

COMMAND_WORDS = sorted({
    "help", "status", "monitor", "hexdump", "keepalive", "auth", "query",
    "vol", "volup", "voldown", "play", "pause", "stop", "send", "raw",
    "decode", "devices", "model", "state", "clear", "quit",
})


# ------------------------------------------------------------------ console

class Abort(Exception):
    """EOF or Ctrl-C at a prompt; callers decide whether that means quit."""


class Console:
    """Serializes output from the reader thread and the prompt."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.prompt = "xboom> "
        self.awaiting_input = False

    def write(self, text: str = "", redraw: bool = False) -> None:
        with self._lock:
            if redraw and self.awaiting_input and sys.stdout.isatty():
                sys.stdout.write("\r\033[K")
            sys.stdout.write(text + "\n")
            if redraw and self.awaiting_input and sys.stdout.isatty():
                sys.stdout.write(self.prompt)
            sys.stdout.flush()

    def ask(self, prompt: str) -> str:
        self.prompt = prompt
        self.awaiting_input = True
        try:
            return input(prompt).strip()
        except EOFError as exc:
            raise Abort from exc
        except KeyboardInterrupt as exc:
            self.write("")
            raise Abort from exc
        finally:
            self.awaiting_input = False


CONSOLE = Console()


# ------------------------------------------------------------------ parsing

def parse_int(text: str) -> int | None:
    text = text.strip()
    try:
        return int(text, 0)
    except ValueError:
        try:
            return int(text, 10)
        except ValueError:
            return None


def parse_hex(text: str) -> bytes | None:
    cleaned = text.replace(" ", "").replace(":", "").replace("-", "")
    if not cleaned:
        return b""
    try:
        return bytes.fromhex(cleaned)
    except ValueError:
        return None


def parse_level(text: str, maximum: int) -> int | None:
    raw = text.strip()
    try:
        if raw.endswith("%"):
            percent = float(raw[:-1])
            return max(0, min(maximum, round(maximum * percent / 100)))
        return max(0, min(maximum, int(raw, 0)))
    except ValueError:
        return None


def parse_on_off(text: str) -> bool | None:
    low = text.lower()
    if low in ("on", "1", "true", "yes"):
        return True
    if low in ("off", "0", "false", "no"):
        return False
    return None


def set_flag(name: str, current: bool, args: list[str]) -> bool:
    if args:
        value = parse_on_off(args[0])
        if value is None:
            CONSOLE.write(f"usage: {name} on|off")
            return current
    else:
        value = not current
    CONSOLE.write(f"{name} {'on' if value else 'off'}")
    if name == "monitor" and value:
        CONSOLE.write("(keepalive replies stay hidden here; "
                      "`./xboom.py monitor` shows every frame)")
    return value


def confirm(question: str, default: bool = False) -> bool:
    suffix = " [Y/n] " if default else " [y/N] "
    try:
        answer = CONSOLE.ask(question + suffix).lower()
    except Abort:
        return False
    if not answer:
        return default
    return answer in ("y", "yes")


# ------------------------------------------------------------------ link

# The session lives in xboom_session.py so the menu and the one-shot CLI share
# one implementation. `Link` stays as the menu-facing name.
Link = Session


# ------------------------------------------------------------------ screens

def show_menu(title: str, items: list[tuple[str, str, str]]) -> None:
    width = max((len(label) for _, label, _ in items), default=0)
    CONSOLE.write("")
    CONSOLE.write(title)
    for key, label, hint in items:
        line = f"  {key:>2}  {label:<{width}}"
        if hint:
            line += f"  {hint}"
        CONSOLE.write(line.rstrip())


def show_status(link: Link) -> None:
    state = "closed" if link.closed else ("dry-run" if link.dry else "connected")
    channel = "-" if link.channel is None else link.channel
    CONSOLE.write(f"link      {state}  {link.addr}  channel {channel}")
    CONSOLE.write(f"model     0x{link.model:02x}  (byte used for outgoing commands)")
    if link.peer_id is None:
        CONSOLE.write("peer id   unknown  (run `query`; not applied automatically)")
    else:
        CONSOLE.write(f"peer id   0x{link.peer_id:02x}  (from query; NOT applied: "
                      "PL7 ignored commands with this byte)")
    CONSOLE.write(f"state     0x{link.state:02x}  (byte in volume frames; "
                  "learned from inbound cmd 0x02)")
    level = link.reported_volume if link.reported_volume is not None \
        else link.last_volume
    volume = "unknown" if level is None else f"{level}/{link.vol_max}"
    CONSOLE.write(f"volume    {volume}"
                  + ("" if level is None else "  (reported)"))
    CONSOLE.write(f"frames    rx={link.rx_count} tx={link.tx_count} "
                  "(keepalive not counted)")
    CONSOLE.write(f"options   monitor={'on' if link.monitor else 'off'}  "
                  f"hexdump={'on' if link.hexdump else 'off'}  "
                  f"keepalive={'on' if link.keepalive else 'off'}  "
                  f"auth={'on' if link.auth else 'off'}")
    if link.last_frame is not None:
        CONSOLE.write(f"last rx   {fmt(link.last_frame, inbound=True)}")


def show_help(link: Link | None = None) -> None:
    maximum = link.vol_max if link is not None else MAX_VOLUME
    model = link.model if link is not None else MODEL
    state = link.state if link is not None else STATE_BYTE
    CONSOLE.write(f"""
Menu: type a number, or any command below. Blank line goes back; 0 quits
from the main menu.

  vol <0-{maximum}|N%>     set volume (cmd 0x02)
  volup / voldown   step from the last level you set
  play|pause|stop   control host media (MPRIS/PipeWire; not an SPP command)
  query             ask for model/firmware (0x16)
  status            link, learned bytes, counters
  monitor [on|off]  print inbound frames
  hexdump [on|off]  print raw bytes instead of the parsed summary
  keepalive [on|off] the app's 3 s 0x0B ping
  auth [on|off]     auto-answer the speaker's 0x14 App Connect frame
  model <byte>      outgoing major byte (current 0x{model:02x})
  state <byte>      state byte used in volume frames (current 0x{state:02x})
  devices           list Bluetooth devices via bluetoothctl
  send <major> <cmd> [hex]   one frame; 0x0e and 0x46 are refused
  raw <hex>         arbitrary bytes, no framing
  decode <hex>      parse locally, nothing is sent
  clear             reset rx/tx counters
  help, quit

Frame: 41 54 <model> <cmd> <len> <payload...> <chk>
       chk = (-(len + sum(payload))) & 0xFF

The level range is per model (LG-PL7: 0..30, shown as 0..100% in the app).
This session uses 0..{maximum}; start with --vol-max if your model differs.
The speaker reports its level in the 0x02 echo and the 0x03 state block, so
volup/voldown use the last readback; if a model stays silent they query once
and then refuse rather than invent a level.
""")


def command_reference() -> None:
    CONSOLE.write("command bytes from PROTOCOL.md "
                  "(static reconstruction unless noted there):")
    for cmd in sorted(COMMANDS):
        CONSOLE.write(f"  0x{cmd:02x}  {COMMANDS[cmd]}")


# ------------------------------------------------------------------ commands

def command_send(link: Link, args: list[str]) -> None:
    if len(args) < 2:
        CONSOLE.write("usage: send <major> <cmd> [hex payload]")
        return
    major = parse_int(args[0])
    cmd = parse_int(args[1])
    if major is None or cmd is None or not (0 <= major <= 255 and 0 <= cmd <= 255):
        CONSOLE.write("major and cmd must be bytes (0-255 or 0x00-0xff)")
        return
    payload = parse_hex("".join(args[2:])) if len(args) > 2 else b""
    if payload is None:
        CONSOLE.write("bad hex payload")
        return
    if cmd in RISKY_COMMANDS:
        CONSOLE.write(f"refusing {RISKY_COMMANDS[cmd]} (cmd 0x{cmd:02x}); "
                      "use `raw <hex>` if you really mean it")
        return
    link.send(build(major, cmd, payload))


def command_raw(link: Link, args: list[str]) -> None:
    if not args:
        CONSOLE.write("usage: raw <hex>")
        return
    data = parse_hex("".join(args))
    if data is None:
        CONSOLE.write("bad hex")
        return
    link.send(data, "raw")


def decode_text(text: str, console: Console = CONSOLE) -> int:
    data = parse_hex(text)
    if data is None:
        console.write("bad hex")
        return 1
    frames, tail = parse_stream(data)
    if not frames:
        console.write("no complete AT frame found")
        return 1
    for frame in frames:
        console.write(fmt(frame))
    if tail:
        console.write(f"trailing ({len(tail)} bytes): {hx(tail)}")
    return 0


def local_media(action: str, dry: bool = False) -> bool:
    """Control the host player; the SPP channel cannot pause A2DP audio."""
    try:
        outcome = xboom_media.control(action, dry_run=dry)
    except KeyboardInterrupt:
        CONSOLE.write("")
        return False
    CONSOLE.write(f"media     {outcome.summary()}")
    return outcome.ok


def dispatch_command(link: Link, line: str) -> bool:
    parts = line.split()
    if not parts:
        return False
    op, args = parts[0].lower(), parts[1:]

    if op in ("help", "?"):
        show_help(link)
    elif op in ("status", "info"):
        show_status(link)
    elif op in ("monitor", "mon"):
        link.monitor = set_flag("monitor", link.monitor, args)
    elif op == "hexdump":
        link.hexdump = set_flag("hexdump", link.hexdump, args)
    elif op in ("keepalive", "ka"):
        link.keepalive = set_flag("keepalive", link.keepalive, args)
    elif op == "auth":
        link.auth = set_flag("auth", link.auth, args)
    elif op == "query":
        link.query()
    elif op in ("vol", "volume"):
        if not args:
            CONSOLE.write(f"usage: vol <0-{link.vol_max}> or vol <N%>")
        else:
            level = parse_level(args[0], link.vol_max)
            if level is None:
                CONSOLE.write(f"not a level: {args[0]!r}")
            else:
                link.set_volume(level)
    elif op in ("volup", "vol+", "+"):
        link.step_volume(1)
    elif op in ("voldown", "vol-", "-"):
        link.step_volume(-1)
    elif op == "play":
        local_media("play", link.dry)
    elif op == "pause":
        local_media("pause", link.dry)
    elif op == "stop":
        local_media("stop", link.dry)
    elif op == "send":
        command_send(link, args)
    elif op == "raw":
        command_raw(link, args)
    elif op == "decode":
        if not args:
            CONSOLE.write("usage: decode <hex>")
        else:
            decode_text(" ".join(args))
    elif op == "devices":
        print_devices()
    elif op in ("model", "state"):
        if not args:
            CONSOLE.write(f"{op} is 0x{getattr(link, op):02x}")
        else:
            value = parse_int(args[0])
            if value is None or not 0 <= value <= 255:
                CONSOLE.write("expected a byte (0-255 or 0x00-0xff)")
            else:
                setattr(link, op, value)
                CONSOLE.write(f"{op} byte 0x{value:02x}")
    elif op == "clear":
        link.rx_count = 0
        link.tx_count = 0
        CONSOLE.write("counters cleared")
    else:
        return False
    return True


# ------------------------------------------------------------------ menus

def volume_menu(link: Link) -> None:
    while True:
        last = "unknown" if link.last_volume is None \
            else f"{link.last_volume}/{link.vol_max}"
        show_menu(f"Volume (last set: {last})", [
            ("1", "Set level", f"0-{link.vol_max} or N%"),
            ("2", "Step up", "+1 from the last set level"),
            ("3", "Step down", "-1 from the last set level"),
            ("0", "Back", ""),
        ])
        try:
            choice = CONSOLE.ask("volume> ")
            if choice in ("", "0", "b", "back", "q"):
                return
            if choice == "1":
                text = CONSOLE.ask(f"level 0-{link.vol_max} or N% "
                                   "(blank cancels): ")
                if text:
                    level = parse_level(text, link.vol_max)
                    if level is None:
                        CONSOLE.write(f"not a level: {text!r}")
                    else:
                        link.set_volume(level)
            elif choice == "2":
                link.step_volume(1)
            elif choice == "3":
                link.step_volume(-1)
            elif not dispatch_command(link, choice):
                CONSOLE.write(f"unknown choice: {choice}")
        except Abort:
            return


def playback_menu(link: Link) -> None:
    while True:
        show_menu("Playback (host media via MPRIS/PipeWire; works on A2DP)", [
            ("1", "Play", "playerctl play"),
            ("2", "Pause", "playerctl pause"),
            ("3", "Stop", "pause; stop only if needed"),
            ("0", "Back", ""),
        ])
        try:
            choice = CONSOLE.ask("playback> ")
            if choice in ("", "0", "b", "back", "q"):
                return
            if choice == "1":
                local_media("play", link.dry)
            elif choice == "2":
                local_media("pause", link.dry)
            elif choice == "3":
                local_media("stop", link.dry)
            elif not dispatch_command(link, choice):
                CONSOLE.write(f"unknown choice: {choice}")
        except Abort:
            return


def status_menu(link: Link) -> None:
    show_status(link)
    while True:
        show_menu("Status", [
            ("1", "Refresh status", ""),
            ("2", "Query speaker", "cmd 0x16, prints the reply"),
            ("3", f"Monitor inbound frames: {'on' if link.monitor else 'off'}", ""),
            ("4", f"Hexdump raw bytes: {'on' if link.hexdump else 'off'}", ""),
            ("5", "Clear counters", ""),
            ("0", "Back", ""),
        ])
        try:
            choice = CONSOLE.ask("status> ")
            if choice in ("", "0", "b", "back", "q"):
                return
            if choice == "1":
                show_status(link)
            elif choice == "2":
                link.query()
            elif choice == "3":
                link.monitor = set_flag("monitor", link.monitor, [])
            elif choice == "4":
                link.hexdump = set_flag("hexdump", link.hexdump, [])
            elif choice == "5":
                link.rx_count = 0
                link.tx_count = 0
                CONSOLE.write("counters cleared")
            elif not dispatch_command(link, choice):
                CONSOLE.write(f"unknown choice: {choice}")
        except Abort:
            return


def settings_menu(link: Link) -> None:
    while True:
        show_menu("Settings", [
            ("1", "Model byte", f"0x{link.model:02x} (outgoing major)"),
            ("2", "State byte", f"0x{link.state:02x} (volume frames)"),
            ("3", "Keepalive", "on" if link.keepalive else "off"),
            ("4", "App-connect auth", "on" if link.auth else "off"),
            ("5", "Monitor", "on" if link.monitor else "off"),
            ("6", "Hexdump", "on" if link.hexdump else "off"),
            ("0", "Back", ""),
        ])
        try:
            choice = CONSOLE.ask("settings> ")
            if choice in ("", "0", "b", "back", "q"):
                return
            if choice in ("1", "2"):
                name = "model" if choice == "1" else "state"
                text = CONSOLE.ask(f"{name} byte (0x00-0xff, blank cancels): ")
                if not text:
                    continue
                value = parse_int(text)
                if value is None or not 0 <= value <= 255:
                    CONSOLE.write("expected a byte (0-255 or 0x00-0xff)")
                else:
                    setattr(link, name, value)
                    CONSOLE.write(f"{name} byte 0x{value:02x}")
                    if name == "state":
                        CONSOLE.write("note: the state byte is usually learned "
                                      "from inbound cmd 0x02 frames")
            elif choice == "3":
                link.keepalive = set_flag("keepalive", link.keepalive, [])
            elif choice == "4":
                link.auth = set_flag("auth", link.auth, [])
            elif choice == "5":
                link.monitor = set_flag("monitor", link.monitor, [])
            elif choice == "6":
                link.hexdump = set_flag("hexdump", link.hexdump, [])
            elif not dispatch_command(link, choice):
                CONSOLE.write(f"unknown choice: {choice}")
        except Abort:
            return


def experimental_menu(link: Link) -> None:
    while True:
        show_menu("Experimental commands "
                  "(static inference; every send asks for confirmation)", [
                      ("1", "Sleep timer", "0x14 [1, minutes] / [0, 0]"),
                      ("2", "Auto-DJ", "0x68 [1, 0=off|1=shuffle|2=sequential]"),
                      ("3", "EQ preset reset", "0x6b [2]"),
                      ("4", "EQ status query", "0x67 [00]"),
                      ("5", "Other command", "cmd byte + payload hex"),
                      ("0", "Back", ""),
                  ])
        try:
            choice = CONSOLE.ask("experimental> ")
            if choice in ("", "0", "b", "back", "q"):
                return
            if choice == "1":
                text = CONSOLE.ask("minutes 0-255 (0 = off, blank cancels): ")
                if not text:
                    continue
                minutes = parse_int(text)
                if minutes is None or not 0 <= minutes <= 255:
                    CONSOLE.write("expected an integer 0..255")
                    continue
                payload = b"\x00\x00" if minutes == 0 else bytes([1, minutes])
                label = "off" if minutes == 0 else f"{minutes} min"
                if confirm(f"send sleep timer {label}? (unverified on this model)"):
                    link.send(build(0x0D, 0x14, payload), f"sleep timer {label}")
            elif choice == "2":
                text = CONSOLE.ask("mode 0=off 1=shuffle 2=sequential "
                                   "(blank cancels): ")
                if not text:
                    continue
                mode = parse_int(text)
                if mode not in (0, 1, 2):
                    CONSOLE.write("expected 0, 1 or 2")
                    continue
                names = {0: "off", 1: "shuffle", 2: "sequential"}
                if confirm(f"send auto-DJ {names[mode]}?"):
                    link.send(build(link.model, 0x68, bytes([1, mode])),
                              f"auto-DJ {names[mode]}")
            elif choice == "3":
                if confirm("send EQ preset reset (0x6b [2])?"):
                    link.send(build(link.model, 0x6B, b"\x02"), "EQ preset reset")
            elif choice == "4":
                link.send(build(link.model, 0x67, b"\x00"), "EQ status query")
            elif choice == "5":
                other_command(link)
            elif not dispatch_command(link, choice):
                CONSOLE.write(f"unknown choice: {choice}")
        except Abort:
            return


def other_command(link: Link) -> None:
    text = CONSOLE.ask("command byte (e.g. 0x49, blank cancels): ")
    if not text:
        return
    cmd = parse_int(text)
    if cmd is None or not 0 <= cmd <= 255:
        CONSOLE.write("expected a byte (0-255 or 0x00-0xff)")
        return
    if cmd in RISKY_COMMANDS:
        CONSOLE.write(f"refusing {RISKY_COMMANDS[cmd]}; `raw` is the only path")
        return
    name = COMMANDS.get(cmd, "unknown command")
    payload_text = CONSOLE.ask(f"{name} (0x{cmd:02x}) payload hex "
                               "(blank = none): ")
    payload = parse_hex(payload_text)
    if payload is None:
        CONSOLE.write("bad hex")
        return
    if confirm(f"send 0x{cmd:02x} payload [{hx(payload)}]?"):
        link.send(build(link.model, cmd, payload), name)


def advanced_menu(link: Link) -> None:
    while True:
        show_menu("Advanced", [
            ("1", "Send frame", "major, cmd, optional payload"),
            ("2", "Raw bytes", "no framing, no checksum"),
            ("3", "Decode hex", "local only, nothing sent"),
            ("4", "Command reference", "cmd byte -> label"),
            ("0", "Back", ""),
        ])
        try:
            choice = CONSOLE.ask("advanced> ")
            if choice in ("", "0", "b", "back", "q"):
                return
            if choice == "1":
                major = CONSOLE.ask(f"major byte (default 0x{link.model:02x}): ")
                cmd_text = CONSOLE.ask("cmd byte: ")
                if not cmd_text:
                    continue
                cmd = parse_int(cmd_text)
                if cmd is None or not 0 <= cmd <= 255:
                    CONSOLE.write("expected a byte (0-255 or 0x00-0xff)")
                    continue
                major_value = link.model if not major else parse_int(major)
                if major_value is None or not 0 <= major_value <= 255:
                    CONSOLE.write("expected a byte for major")
                    continue
                if cmd in RISKY_COMMANDS:
                    CONSOLE.write(f"refusing {RISKY_COMMANDS[cmd]}; "
                                  "use raw if you really mean it")
                    continue
                payload_text = CONSOLE.ask("payload hex (blank = none): ")
                payload = parse_hex(payload_text)
                if payload is None:
                    CONSOLE.write("bad hex")
                    continue
                link.send(build(major_value, cmd, payload))
            elif choice == "2":
                text = CONSOLE.ask("bytes as hex: ")
                if not text:
                    continue
                data = parse_hex(text)
                if data is None:
                    CONSOLE.write("bad hex")
                    continue
                link.send(data, "raw")
            elif choice == "3":
                text = CONSOLE.ask("hex to decode: ")
                if text:
                    decode_text(text)
            elif choice == "4":
                command_reference()
            elif not dispatch_command(link, choice):
                CONSOLE.write(f"unknown choice: {choice}")
        except Abort:
            return


# ------------------------------------------------------------------ devices

def print_devices(console: Console = CONSOLE) -> int:
    try:
        adapter, found = xboom_devices.list_devices()
    except xboom_devices.DeviceError as exc:
        console.write(str(exc))
        return 1
    console.write(xboom_devices.format_table(adapter, found,
                                             xboom_devices.load_last()))
    return 0


def choose_device(value: str | None = None,
                  console: Console = CONSOLE) -> str:
    try:
        return xboom_devices.resolve(value, allow_prompt=True,
                                     console=console).addr
    except xboom_devices.DeviceError as exc:
        raise SystemExit(str(exc)) from exc


def main_menu_items(link: Link) -> list[tuple[str, str, str]]:
    return [
        ("1", "Volume", "set or step"),
        ("2", "Playback", "host media: play / pause / stop"),
        ("3", "Status", "query, counters, toggles"),
        ("4", "Toggle monitor", "on" if link.monitor else "off"),
        ("5", "Settings", "model/state byte, keepalive, auth"),
        ("6", "Experimental", "unverified commands; asks first"),
        ("7", "Advanced", "raw send, decode"),
        ("8", "Help", ""),
        ("0", "Quit", ""),
    ]


def repl(link: Link) -> None:
    CONSOLE.write("Inbound frames are hidden until you turn on monitor (4).")
    CONSOLE.write("Pick a number, or type a command such as `vol 15` or `play`.")
    show_menu("Main menu", main_menu_items(link))
    while True:
        try:
            choice = CONSOLE.ask("xboom> ")
        except Abort:
            CONSOLE.write("")
            return
        if not choice:
            show_menu("Main menu", main_menu_items(link))
            continue
        if choice in ("0", "q", "quit", "exit"):
            return
        if choice == "1":
            volume_menu(link)
        elif choice == "2":
            playback_menu(link)
        elif choice == "3":
            status_menu(link)
        elif choice == "4":
            link.monitor = set_flag("monitor", link.monitor, [])
        elif choice == "5":
            settings_menu(link)
        elif choice == "6":
            experimental_menu(link)
        elif choice == "7":
            advanced_menu(link)
        elif choice == "8":
            show_help(link)
        elif not dispatch_command(link, choice):
            CONSOLE.write(f"unknown choice: {choice} (type help)")


def setup_readline() -> None:
    if readline is None:
        return
    try:
        readline.read_history_file(HISTORY_FILE)
    except OSError:
        pass
    readline.set_history_length(500)

    def complete(text: str, state: int):
        options = [word for word in COMMAND_WORDS if word.startswith(text)]
        return options[state] if state < len(options) else None

    readline.set_completer(complete)
    readline.parse_and_bind("tab: complete")


def save_history() -> None:
    if readline is None or not sys.stdin.isatty():
        return
    try:
        readline.write_history_file(HISTORY_FILE)
    except OSError:
        pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Menu-driven raw control for LG XBOOM speakers",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Protocol notes and claim provenance: PROTOCOL.md")
    parser.add_argument("mode", nargs="?", choices=["repl", "monitor"],
                        default="repl")
    parser.add_argument("--addr", help="speaker MAC or name (default: auto-select)")
    parser.add_argument("--channel", type=int, help="RFCOMM channel (default: probe)")
    parser.add_argument("--model", type=lambda x: int(x, 0), default=MODEL,
                        help=f"outgoing major byte (default {MODEL})")
    parser.add_argument("--state", type=lambda x: int(x, 0), default=STATE_BYTE,
                        help=f"state byte in volume frames (default 0x{STATE_BYTE:02x})")
    parser.add_argument("--vol-max", type=int, default=MAX_VOLUME,
                        help=f"highest level the model accepts (default {MAX_VOLUME})")
    parser.add_argument("--dry-run", action="store_true",
                        help="menu without a socket; frames are printed")
    parser.add_argument("--decode", metavar="HEX",
                        help="decode frames locally and exit")
    parser.add_argument("--list-devices", action="store_true",
                        help="list Bluetooth devices and exit")
    parser.add_argument("--no-keepalive", action="store_true",
                        help="do not send the 3 s 0x0B ping")
    parser.add_argument("--no-auth", action="store_true",
                        help="do not answer the 0x14 App Connect frame")
    parser.add_argument("--timeout", type=float, default=8.0,
                        help="per-channel connect timeout in seconds")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)

    if args.decode is not None:
        return decode_text(args.decode)
    if args.list_devices:
        return print_devices()
    if not 1 <= args.vol_max <= 255:
        CONSOLE.write("--vol-max must be 1..255")
        return 2

    if args.dry_run:
        addr = args.addr or "00:00:00:00:00:00"
    else:
        try:
            addr = choose_device(args.addr)
        except Abort:
            return 130

    link = Link(addr, args.channel, args.dry_run,
                model=args.model, state=args.state,
                vol_max=args.vol_max, timeout=args.timeout,
                console=CONSOLE)
    link.keepalive = not args.no_keepalive
    link.auth = not args.no_auth
    if args.mode == "monitor":
        link.monitor = True
        link.show_keepalive = True

    if args.mode == "monitor" and args.dry_run:
        CONSOLE.write("monitor mode needs a socket; drop --dry-run")
        return 2

    try:
        link.open()
        if not args.dry_run:
            xboom_devices.remember(link.addr)
    except ConnectError as exc:
        CONSOLE.write(str(exc))
        CONSOLE.write("hint: the speaker usually allows one SPP client; "
                      "disconnect the phone/app first")
        return 1
    except OSError as exc:
        CONSOLE.write(f"connect failed: {exc}")
        return 1

    try:
        if args.mode == "monitor":
            CONSOLE.write("monitor mode: Ctrl-C to stop; only keepalive/auth "
                          "are sent")
            while not link.closed:
                time.sleep(0.2)
        else:
            setup_readline()
            try:
                repl(link)
            finally:
                save_history()
    except KeyboardInterrupt:
        pass
    finally:
        link.close()
        CONSOLE.write(f"closed (rx={link.rx_count} tx={link.tx_count})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
