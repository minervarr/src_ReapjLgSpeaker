#!/usr/bin/env python3
"""SPP session state for LG XBOOM speakers.

One object owns the RFCOMM socket, the 3 s keepalive, the App Connect ack, the
learned bytes (model, state, peer id) and the frame counters. Both the menu and
the one-shot CLI use it, so lifecycle rules cannot drift between them.

This module does no I/O on import: `xboom_link` is imported for the transport
helpers, and the socket is only opened by `Session.open()`.

Observed rules preserved here:

- only keepalive and the 0x14 App Connect ack are automatic; volume, playback
  and lighting are never applied implicitly;
- the level is read back from the `07/02` echo and the `07/03` state block on
  models that report it; `step_volume` queries once, then refuses if the model
  stays silent instead of inventing a level;
- inbound command bytes are a different namespace than outbound ones; labels
  come from `xboom_proto`/`xboom_atlas` accordingly.
"""
from __future__ import annotations

import select
import sys
import threading
import time
from collections import deque
from typing import Callable

from xboom_atlas import MAJOR_DEVICE, Mood, label
from xboom_link import ConnectError, connect_speaker
from xboom_proto import KEEPALIVE, Frame, build, fmt, hx, parse_stream

DEFAULT_MODEL = 7           # k6.a.f15443d; see PROTOCOL.md "Frame format"
DEFAULT_STATE = 0x1E        # PL7-observed state byte; overridable, learned on rx
DEFAULT_VOL_MAX = 30        # PL7 range; other models use --vol-max
DEFAULT_TIMEOUT = 8.0
AUTH_ACK_INTERVAL = 5.0     # the speaker re-sends 0x14 after each ack; do not loop


class Console:
    """Minimal output sink; the menu passes its richer console instead."""

    awaiting_input = False

    def __init__(self, stream=None) -> None:
        self.stream = stream or sys.stdout

    def write(self, text: str = "", redraw: bool = False) -> None:
        self.stream.write(text + "\n")
        self.stream.flush()


class Session:
    def __init__(
        self,
        addr: str,
        channel: int | None = None,
        dry: bool = False,
        model: int = DEFAULT_MODEL,
        state: int = DEFAULT_STATE,
        vol_max: int = DEFAULT_VOL_MAX,
        timeout: float = DEFAULT_TIMEOUT,
        console: Console | None = None,
        keepalive: bool = True,
        auth: bool = True,
        on_frame: Callable[[Frame], None] | None = None,
    ) -> None:
        self.addr = addr
        self.channel = channel
        self.dry = dry
        self.timeout = timeout
        self.model = model & 0xFF
        self.state = state & 0xFF
        self.vol_max = vol_max
        self.console = console or Console()
        self.keepalive = keepalive
        self.auth = auth
        self.on_frame = on_frame
        self.sock = None
        self.closed = False
        self.dry_run = dry
        self.monitor = False
        self.show_keepalive = False
        self.hexdump = False
        self.rx_count = 0
        self.tx_count = 0
        self.peer_id: int | None = None
        self.firmware: tuple[int, int] | None = None
        self.state_block: bytes | None = None
        self.eq_block: bytes | None = None
        self.eq_preset: int | None = None
        self.dual_play_block: bytes | None = None
        self.lighting_blocks: dict[int, bytes] = {}
        self.lighting_theme: int | None = None
        self.lighting_mood: int | None = None
        self.lighting_supported: tuple[int, ...] | None = None
        self.lighting_colors: dict[int, tuple[int, ...]] = {}
        self.lighting_jellybean: tuple[int, int, int] | None = None
        self.mood_supported: bool | None = None
        self.mood_list: tuple[int, ...] | None = None
        self.last_volume: int | None = None
        self.reported_volume: int | None = None
        self.last_frame: Frame | None = None
        self.history: deque[tuple[float, str, Frame]] = deque(maxlen=500)
        self._pending = b""
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._last_auth_ack = 0.0

    # -- connection ----------------------------------------------------
    def open(self) -> None:
        if self.dry:
            self.console.write("[dry-run] no socket; frames are printed, nothing is sent")
            return
        self.sock, self.channel, self._pending = connect_speaker(
            self.addr, self.channel, timeout=self.timeout)
        self.console.write(f"Connected to {self.addr} "
                           f"(RFCOMM channel {self.channel}).")
        for target in (self._reader, self._pinger):
            thread = threading.Thread(target=target, daemon=True)
            thread.start()
            self._threads.append(thread)

    def close(self) -> None:
        if self.closed:
            return
        self._stop.set()
        self.closed = True
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
        for thread in self._threads:
            thread.join(timeout=1.5)

    def reconnect(self) -> None:
        """Close and open again with the same parameters.

        Best effort: the caller decides whether a failure is fatal. The learned
        model/state bytes are kept; the peer id is re-learned from the query.
        """
        self.close()
        self.closed = False
        self._stop = threading.Event()
        self._threads = []
        self._pending = b""
        self._last_auth_ack = 0.0
        self.open()

    # -- io ------------------------------------------------------------
    def send(self, frame: bytes, note: str = "", quiet: bool = False) -> bool:
        self.tx_count += 1
        suffix = f"   ; {note}" if note else ""
        if not quiet:
            self.console.write(f"tx {hx(frame)}{suffix}",
                               redraw=getattr(self.console, "awaiting_input", False))
        if self.dry:
            return True
        if self.sock is None:
            self.console.write("not connected",
                               redraw=getattr(self.console, "awaiting_input", False))
            return False
        try:
            self.sock.sendall(frame)
        except OSError as exc:
            self.console.write(f"send failed: {exc}",
                               redraw=getattr(self.console, "awaiting_input", False))
            return False
        return True

    def send_command(self, cmd: int, payload: bytes = b"", major: int | None = None,
                     note: str | None = None) -> bool:
        target = self.model if major is None else major & 0xFF
        policy = MAJOR_DEVICE if major is None else f"0x{major:02x}"
        text = label(cmd, policy) if note is None else note
        return self.send(build(target, cmd, payload), text)

    def query_state(self) -> None:
        """Ask for the 0x03 state block (observed on the PL7)."""
        self.send(build(self.model, 0x03), "state query")

    def query_all(self) -> None:
        """Read every state block the capture showed the app requesting."""
        self.query()
        self.query_state()
        self.send(build(self.model, 0x67, b"\x00"), "eq status query")
        # Do not send 0x1F here: [0, preset] selects a preset, it does not query
        # one (hardware 2026-10-24). The band block arrives on 0x67.
        self.send(build(self.model, 0x48), "dual-play query")
        # Match the app: supported lists first, then CURRENT_STATUS (empty
        # payload). The CURRENT_STATUS reply is [0, theme] (capture 2026-10-24).
        for subtype in (0x02, 0x05):
            self.send(build(self.model, 0x49, bytes([subtype])),
                      f"lighting query {subtype}")
        self.send(build(self.model, 0x49), "lighting current status")
        # The app queries mood only when the device advertises it; a device
        # without mood lighting stays silent (observed on the PL7).
        for subtype in (Mood.CURRENT_STATUS, Mood.SUPPORTED_MOOD_LIST):
            self.send(build(self.model, 0x69, bytes([subtype])),
                      f"mood query {int(subtype)}")

    def query(self) -> None:
        # The app queries both namespaces (capture 2026-10-24): major 0 answers
        # [00]; major 0x0D answers the peer id + firmware.
        self.send(build(0x00, 0x16), "query (controller)")
        self.send(build(0x0D, 0x16), "query model/firmware")

    def set_volume(self, level: int) -> None:
        level = max(0, min(self.vol_max, int(level)))
        frame = build(self.model, 0x02, bytes([self.state & 0xFF, level & 0xFF]))
        if self.send(frame, f"volume {level}/{self.vol_max}"):
            self.last_volume = level

    def refresh_volume(self, wait: float = 0.6) -> int | None:
        """Query the 0x03 state block and return the reported level, if any."""
        self.query_state()
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline and self.reported_volume is None:
            time.sleep(0.05)
        return self.reported_volume

    def step_volume(self, delta: int) -> None:
        baseline = self.last_volume
        if baseline is None:
            baseline = self.reported_volume
        if baseline is None:
            self.console.write("no level readback yet; querying the state block")
            baseline = self.refresh_volume()
        if baseline is None:
            self.console.write("the speaker did not report a level; "
                               "set one with `volume <n>` first")
            return
        self.set_volume(baseline + delta)

    # -- background ----------------------------------------------------
    def _reader(self) -> None:
        buf, self._pending = self._pending, b""
        frames, buf = parse_stream(buf)
        for frame in frames:
            self._handle_rx(frame)
        while not self._stop.is_set():
            sock = self.sock
            if sock is None:
                return
            try:
                ready, _, _ = select.select([sock], [], [], 0.3)
            except (OSError, ValueError):
                return
            if not ready:
                continue
            try:
                chunk = sock.recv(4096)
            except OSError as exc:
                if not self._stop.is_set():
                    self.console.write(f"receive failed: {exc}", redraw=True)
                return
            if not chunk:
                if not self._stop.is_set():
                    self.console.write("link closed by peer", redraw=True)
                    self.closed = True
                return
            buf += chunk
            frames, buf = parse_stream(buf)
            for frame in frames:
                self._handle_rx(frame)

    def _handle_rx(self, frame: Frame) -> None:
        self.rx_count += 1
        self.last_frame = frame
        self.history.append((time.time(), "rx", frame))
        self._learn(frame)
        keepalive_reply = (frame.cmd == 0x0B and frame.model == 0x00
                           and frame.payload == b"\x07")
        if self.monitor and (self.show_keepalive or not keepalive_reply):
            if self.hexdump:
                text = f"rx {hx(frame.raw)}"
            else:
                text = f"rx {fmt(frame, raw=False, inbound=True)}"
            self.console.write(text, redraw=True)
        if self.auth and frame.cmd == 0x14 and len(frame.payload) == 6:
            # The speaker re-sends App Connect immediately after every ack, so
            # acking each repeat is a feedback loop. Rate-limit instead; the app
            # retries up to four times, one ack per interval is enough.
            now = time.monotonic()
            if now - self._last_auth_ack >= AUTH_ACK_INTERVAL:
                self._last_auth_ack = now
                self.send(build(0x00, 0x14, b"\x01" + frame.payload),
                          "app-connect ack", quiet=True)
        if self.on_frame is not None:
            self.on_frame(frame)

    def _learn(self, frame: Frame) -> None:
        # State byte reported in cmd 0x02 frames (PROTOCOL.md, on-device).
        if frame.cmd == 0x02 and frame.payload:
            self.state = frame.payload[0]
            if len(frame.payload) >= 2:
                # The PL7 echoes volume writes as 07/02 [state, level].
                self.reported_volume = frame.payload[1]
                self.last_volume = frame.payload[1]
        if frame.cmd == 0x67:
            self.eq_block = frame.payload
        elif frame.cmd == 0x48:
            self.dual_play_block = frame.payload
        elif frame.cmd == 0x49 and frame.payload:
            subtype = frame.payload[0]
            self.lighting_blocks[subtype] = frame.payload
            # Empty-payload query reply: [CURRENT_STATUS=0, theme].
            if subtype == 0 and len(frame.payload) >= 2:
                self.lighting_theme = frame.payload[1]
            elif subtype == 2 and len(frame.payload) >= 2:
                # Supported theme list; mirror g6.l: subtype 2 clears the
                # list, then adds every remaining byte.
                self.lighting_supported = tuple(frame.payload[1:])
            elif subtype == 7 and len(frame.payload) >= 4:
                self.lighting_jellybean = (frame.payload[1], frame.payload[2],
                                           frame.payload[3])
            elif subtype == 5:
                # [theme, count, colour...] pairs. g6.l parses this list into
                # k6.a; the PL7 advertises only theme 26 with colours 20..25.
                pos = 1
                found: dict[int, tuple[int, ...]] = {}
                while pos + 1 < len(frame.payload):
                    theme = frame.payload[pos]
                    count = frame.payload[pos + 1]
                    colors = frame.payload[pos + 2:pos + 2 + count]
                    if len(colors) != count:
                        break
                    found[theme] = tuple(colors)
                    pos += 2 + count
                self.lighting_colors.update(found)
        elif frame.cmd == 0x69 and frame.payload:
            # The PL7 does not answer these queries; models with mood
            # lighting do (g6.l sends [0] and [2] when the capability bit is
            # set). Any reply is enough to know the feature exists.
            if frame.payload[0] == 0:
                self.mood_supported = True
                if len(frame.payload) >= 2:
                    self.lighting_mood = frame.payload[1]
            elif frame.payload[0] == 2:
                self.mood_supported = True
                self.mood_list = tuple(frame.payload[1:])
        elif (frame.cmd == 0x1F and len(frame.payload) == 2
              and frame.payload[0] == 0x00):
            self.eq_preset = frame.payload[1]
        # 0x03 reply is the state block; its fields are not fully mapped yet,
        # so keep the raw bytes instead of inventing a volume readback.
        if frame.cmd == 0x03:
            self.state_block = frame.payload
            # PL7 layout observed 2026-10-24: [ff, 00, state, volume, ...].
            # Gate on the signature so another model's block is not misread.
            if (len(frame.payload) >= 4 and frame.payload[0] == 0xFF
                    and frame.payload[1] == 0x00):
                self.state = frame.payload[2]
                self.reported_volume = frame.payload[3]
                self.last_volume = frame.payload[3]
        # 0x0D/0x16 is the peer-id/firmware reply: [00, major, minor]. The
        # major-0 query reply is a single [00] and must not be mistaken for it.
        if (frame.cmd == 0x16 and len(frame.payload) >= 3
                and frame.payload[0] == 0x00):
            self.peer_id = frame.model
            self.firmware = (frame.payload[1], frame.payload[2])

    def _pinger(self) -> None:
        while not self._stop.is_set():
            if self.keepalive and self.sock is not None:
                try:
                    self.sock.sendall(KEEPALIVE)
                except OSError:
                    return
            self._stop.wait(3.0)


__all__ = [
    "ConnectError",
    "Console",
    "DEFAULT_MODEL",
    "DEFAULT_STATE",
    "DEFAULT_VOL_MAX",
    "Session",
]
