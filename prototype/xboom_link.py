#!/usr/bin/env python3
"""RFCOMM transport helpers for LG XBOOM speakers (Linux/BlueZ).

Kept apart from xboom_proto.py so the codec stays unit-testable without a
Bluetooth stack. Only the CLIs and tests import this; nothing here runs on
import.
"""
from __future__ import annotations

import select
import socket
import time

from xboom_proto import KEEPALIVE, parse_stream

# Channels that answered on the LG-PL7 (PROTOCOL.md "On-device findings").
# 1 and 2 speak the AT protocol; 4 and 13 open but only emit ff 55 ... noise,
# so probing validates with a keepalive instead of trusting connect().
DEFAULT_CHANNELS = (1, 2, 4, 13)
FALLBACK_CHANNELS = tuple(ch for ch in range(1, 31) if ch not in DEFAULT_CHANNELS)


class ConnectError(RuntimeError):
    """No RFCOMM channel produced a valid XBOOM frame."""


def open_rfcomm(addr: str, channel: int, timeout: float = 8.0) -> socket.socket:
    sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM,
                         socket.BTPROTO_RFCOMM)
    sock.settimeout(timeout)
    try:
        sock.connect((addr, channel))
    except OSError:
        sock.close()
        raise
    sock.settimeout(None)
    return sock


def speaks_protocol(sock: socket.socket, wait: float = 1.5) -> tuple[bool, bytes]:
    """Send the app keepalive and look for a well-formed reply.

    Returns (recognised, received_bytes). The bytes are handed back so the
    caller can replay them to its reader: probing must not swallow an App
    Connect frame.
    """
    received = b""
    try:
        sock.sendall(KEEPALIVE)
    except OSError:
        return False, received
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        try:
            ready, _, _ = select.select([sock], [], [], 0.2)
        except (OSError, ValueError):
            return False, received
        if not ready:
            continue
        try:
            chunk = sock.recv(4096)
        except OSError:
            return False, received
        if not chunk:
            return False, received
        received += chunk
        frames, _ = parse_stream(received)
        if any(frame.ok for frame in frames):
            return True, received
    return False, received


def connect_speaker(
    addr: str,
    channel: int | None = None,
    channels: tuple[int, ...] = DEFAULT_CHANNELS,
    timeout: float = 8.0,
    scan_all: bool = True,
) -> tuple[socket.socket, int, bytes]:
    """Return (socket, channel, bytes seen while probing).

    An explicit channel is trusted (the caller may know better than the
    probe). Otherwise known channels are tried first and each one must answer
    the keepalive with a valid frame; only then is the rest of 1..30 scanned.
    The third element is empty for an explicit channel.
    """
    tried: list[str] = []
    order = [channel] if channel is not None else list(channels)
    if channel is None and scan_all:
        order += list(FALLBACK_CHANNELS)

    for candidate in order:
        try:
            sock = open_rfcomm(addr, candidate, timeout)
        except OSError as exc:
            tried.append(f"{candidate}: {exc.strerror or exc}")
            continue
        if channel is not None:
            return sock, candidate, b""
        recognised, received = speaks_protocol(sock)
        if recognised:
            return sock, candidate, received
        sock.close()
        tried.append(f"{candidate}: no AT reply")

    detail = "; ".join(tried) if tried else "no channels tried"
    raise ConnectError(f"no usable RFCOMM channel on {addr} ({detail})")
