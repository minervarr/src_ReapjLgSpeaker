#!/usr/bin/env python3
"""Raw one-shot control of LG XBOOM speakers over Bluetooth SPP (RFCOMM).

Protocol reconstructed from com.lge.media.lgxboom 1.12.41; see PROTOCOL.md.
Framing and the PL7 findings there are observed; the remaining command
semantics are static inference.

Frame: 41 54 <model> <cmd> <len> <payload...> <chk>
       chk = (-(len + sum(payload))) & 0xFF

Linux needs Bluetooth permissions (root, or CAP_NET_ADMIN / the bluetooth
group depending on your stack) and a BlueZ daemon. This is the scriptable
counterpart to xboom.py; run `./xboom.py` for the menu.

Examples:
  ./xboomctl.py --addr AA:BB:CC:DD:EE:FF play
  ./xboomctl.py --addr AA:BB:CC:DD:EE:FF volume 30
  ./xboomctl.py --addr AA:BB:CC:DD:EE:FF --dry-run volume 30
  ./xboomctl.py --addr AA:BB:CC:DD:EE:FF --vol-max 30 volume 30
  ./xboomctl.py --addr AA:BB:CC:DD:EE:FF listen
  ./xboomctl.py --decode 41540f0a0000

`play`/`pause` are SPP display notifications, not A2DP controls. There is no
outbound stop: 0x0C is the speaker's stop request to the phone app (g6.l.D).
`stop` is kept as a raw protocol probe; use `xboom stop` to control host media.
"""
from __future__ import annotations

import argparse
import select
import sys
import time

from xboom_link import ConnectError, connect_speaker
from xboom_proto import build, hx, parse_stream

DEFAULT_MODEL = 0xFF          # app default before the speaker identifies itself
DEFAULT_STATE = 40            # k6.a state byte default (0x28)
DEFAULT_VOL_MAX = 100         # app-style range; the PL7 accepts 0..30
DEFAULT_EXTRA = None


# ---------------------------------------------------------------- transport

def send_frame(sock, frame: bytes, dry: bool) -> None:
    print(f"tx {hx(frame)}")
    if not dry and sock is not None:
        sock.sendall(frame)


def listen(sock, seconds: float | None, initial: bytes = b"") -> None:
    if sock is None:
        return
    buf = initial
    deadline = None if seconds is None else time.time() + seconds
    while True:
        if deadline is not None and time.time() > deadline:
            return
        try:
            ready, _, _ = select.select([sock], [], [], 0.5)
        except (OSError, ValueError):
            return
        if not ready:
            continue
        try:
            chunk = sock.recv(4096)
        except OSError as exc:
            print(f"receive failed: {exc}", file=sys.stderr)
            return
        if not chunk:
            print("peer closed")
            return
        buf += chunk
        frames, buf = parse_stream(buf)
        for frame in frames:
            print(f"rx model=0x{frame.model:02x} cmd=0x{frame.cmd:02x} "
                  f"len={len(frame.payload)} "
                  f"chk={'ok' if frame.ok else 'BAD'} {hx(frame.raw)}")


# ---------------------------------------------------------------- commands

def cmd_play(a) -> bytes:
    return build(a.model, 0x0A)


def cmd_pause(a) -> bytes:
    return build(a.model, 0x0B)


def cmd_stop(a) -> bytes:
    return build(a.model, 0x0C)


def cmd_volume(a) -> bytes:
    level = max(0, min(a.vol_max, a.level))
    if a.extra is None:
        return build(a.model, 0x02, bytes([a.state, level]))
    return build(a.model, 0x02, bytes([a.state, level, a.extra]))


def cmd_channel_volume(a) -> bytes:
    # payload order is model-dependent; the app picks it from device state
    level = min(255, max(0, min(a.vol_max, a.level)) + 50)
    if a.reversed_order:
        return build(a.model, 0x2E, bytes([level, a.channel]))
    return build(a.model, 0x2E, bytes([a.channel, level]))


def cmd_lighting(a) -> bytes:
    return build(a.model, 0x49, bytes([a.zone, a.mode]))


def cmd_sleep(a) -> bytes:
    # The app hardcodes major 13 for the sleep timer (BTControllerService.B1).
    if a.minutes == 0:
        return build(0x0D, 0x14, b"\x00\x00")
    return build(0x0D, 0x14, bytes([1, a.minutes & 0xFF]))


def cmd_one_touch(a) -> bytes:
    # The app hardcodes major 13 for one-touch (BTControllerService.y1).
    if a.mode == 0:
        return build(0x0D, 0x5A, b"\x00")
    return build(0x0D, 0x5A, bytes([1, 0, 0, 0, a.mode & 0xFF]))


def cmd_send(a) -> bytes:
    return build(a.model, a.cmd, bytes.fromhex(a.payload) if a.payload else b"")


def cmd_raw(a) -> bytes:
    return bytes.fromhex(a.hex)


SUBCOMMANDS = {
    "play": cmd_play,
    "pause": cmd_pause,
    "stop": cmd_stop,
    "volume": cmd_volume,
    "channel-volume": cmd_channel_volume,
    "lighting": cmd_lighting,
    "sleep": cmd_sleep,
    "one-touch": cmd_one_touch,
    "send": cmd_send,
    "raw": cmd_raw,
}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--addr", help="speaker Bluetooth MAC, AA:BB:CC:DD:EE:FF")
    p.add_argument("--channel", type=int, help="RFCOMM channel (default: probe)")
    p.add_argument("--model", type=lambda x: int(x, 0), default=DEFAULT_MODEL,
                   help="model id byte (default 0xFF until learned)")
    p.add_argument("--state", type=lambda x: int(x, 0), default=DEFAULT_STATE,
                   help="state byte used in volume frames (default 40/0x28)")
    p.add_argument("--extra", type=lambda x: int(x, 0), default=DEFAULT_EXTRA,
                   help="add a third volume byte (some models)")
    p.add_argument("--vol-max", type=int, default=DEFAULT_VOL_MAX,
                   help="clamp volume level to 0..N (default 100; PL7 uses 30)")
    p.add_argument("--timeout", type=float, default=8.0)
    p.add_argument("--dry-run", action="store_true", help="print frames only")
    p.add_argument("--decode", metavar="HEX", help="decode a hex frame/capture")
    p.add_argument("--listen-seconds", type=float, default=None)

    sub = p.add_subparsers(dest="op")
    sub.add_parser("play", help="SPP play notification (display only)")
    sub.add_parser("pause", help="SPP pause notification (display only)")
    sub.add_parser("stop", help="raw 0x0c probe; inbound-only, no A2DP control")
    sub.add_parser("listen")

    v = sub.add_parser("volume"); v.add_argument("level", type=int)
    cv = sub.add_parser("channel-volume")
    cv.add_argument("channel", type=int); cv.add_argument("level", type=int)
    cv.add_argument("--reversed-order", action="store_true")
    li = sub.add_parser("lighting")
    li.add_argument("mode", type=lambda x: int(x, 0))
    li.add_argument("--zone", type=lambda x: int(x, 0), default=0)
    sl = sub.add_parser("sleep"); sl.add_argument("minutes", type=int)
    ot = sub.add_parser("one-touch"); ot.add_argument("mode", type=int)
    sd = sub.add_parser("send")
    sd.add_argument("cmd", type=lambda x: int(x, 0))
    sd.add_argument("payload", nargs="?", default="")
    rw = sub.add_parser("raw"); rw.add_argument("hex")

    a = p.parse_args(argv)

    if a.decode:
        try:
            data = bytes.fromhex(a.decode.replace(" ", "").replace(":", ""))
        except ValueError:
            print("bad hex")
            return 1
        frames, tail = parse_stream(data)
        if not frames:
            print("no complete AT frame found")
            return 1
        for frame in frames:
            print(f"model=0x{frame.model:02x} cmd=0x{frame.cmd:02x} "
                  f"len={len(frame.payload)} "
                  f"chk={'ok' if frame.ok else 'BAD'} "
                  f"payload={hx(frame.payload)}")
        if tail:
            print(f"trailing ({len(tail)} bytes): {hx(tail)}")
        return 0

    if not a.op:
        p.print_help()
        return 2
    if not a.addr and not a.dry_run:
        p.error("--addr is required unless --dry-run is used")
    if not 0 <= a.vol_max <= 255:
        p.error("--vol-max must be 0..255")

    sock = None
    pending = b""
    if not a.dry_run:
        try:
            sock, channel, pending = connect_speaker(a.addr.upper(), a.channel,
                                                     timeout=a.timeout)
        except ConnectError as exc:
            print(str(exc), file=sys.stderr)
            print("hint: the speaker usually allows one SPP client", file=sys.stderr)
            return 1
        print(f"connected {a.addr} channel {channel}")

    try:
        if a.op == "listen":
            if sock is None:
                print("listen needs a socket; drop --dry-run")
                return 2
            listen(sock, a.listen_seconds, pending)
            return 0
        try:
            frame = SUBCOMMANDS[a.op](a)
        except ValueError as exc:
            print(f"invalid argument: {exc}", file=sys.stderr)
            return 2
        send_frame(sock, frame, a.dry_run)
        if sock is not None:
            # brief read-back: speakers often answer with a status frame
            time.sleep(0.3)
            listen(sock, 1.0, pending)
    finally:
        if sock is not None:
            sock.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
