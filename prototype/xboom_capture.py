#!/usr/bin/env python3
"""Analyse Android HCI snoop logs (btsnoop) for LG XBOOM AT frames.

The official app speaks the protocol in PROTOCOL.md over Classic RFCOMM. A
btsnoop capture is therefore ground truth: it contains the exact frames the app
sends and the exact replies the speaker produces, including the inbound
commands that the static analysis could not fully map.

Pipeline:

    btsnoop record -> HCI packet (H4 type) -> ACL L2CAP PDU -> RFCOMM bytes
                   -> AT frame (41 54 ...) with direction and timestamp

Only the frame codec is shared with the live tools (`xboom_proto`); this file
does no Bluetooth I/O and imports no socket module.

Resynchronisation policy: captured RFCOMM streams contain RFCOMM headers and,
on some stacks, credit bytes. Instead of trusting every header, the scanner
looks for `41 54`, requires a complete frame and a valid checksum, and on a
checksum failure advances one byte and retries. A false `41 54` in noise can
therefore never swallow the rest of the stream.

Usage:
  ./xboom_capture.py analyze evidence/capture-volume.btsnoop
  ./xboom_capture.py evidence/capture-volume.btsnoop --json
  ./xboom_capture.py analyze FILE --direction tx --cmd 0x02
"""
from __future__ import annotations

import argparse
import json
import struct
import sys
from bisect import bisect_left
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from xboom_proto import Frame, checksum, describe, hx

BTSNOOP_MAGIC = b"btsnoop\x00"
# btsnoop timestamps count microseconds since year 0; this is 1970-01-01.
EPOCH_OFFSET_US = 0x00DCDDB30F2F8000

DATALINK_H4 = 1001
DATALINK_USB = 1002

H4_COMMAND = 0x01
H4_ACL = 0x02
H4_SCO = 0x03
H4_EVENT = 0x04

ACL_CIDS = 0x0001  # L2CAP signalling channel
RFCOMM_PSM = 0x0003


@dataclass(frozen=True)
class Record:
    ts: float          # unix seconds
    direction: str     # "tx" = host/phone -> controller, "rx" = controller -> host
    datalink: int
    flags: int
    payload: bytes


@dataclass(frozen=True)
class Event:
    ts: float
    direction: str
    cid: int
    frame: Frame


# ------------------------------------------------------------------ btsnoop

def _plausible_ts(ts_us: int) -> bool:
    """A btsnoop timestamp must land between 2000 and 2100."""
    low = EPOCH_OFFSET_US + 946_684_800_000_000      # 2000-01-01
    high = EPOCH_OFFSET_US + 4_102_444_800_000_000   # 2100-01-01
    return low <= ts_us <= high


def _read_layout(data: bytes, offset: int, header_size: int) -> list[Record] | None:
    """Parse records with one header layout; None when it does not fit.

    Two layouts are in the wild:

    classic (20 bytes)  orig, incl, ts(8), flags
    Android GD (24)     orig, incl, flags, drops, ts(8)

    The 24-byte form is what Android 13+ writes; the first field that moves is
    the timestamp, so a wrong choice produces implausible years and misaligned
    payloads. Trying both and validating every timestamp is safer than sniffing
    the datalink alone.
    """
    records: list[Record] = []
    while offset + header_size <= len(data):
        _orig, included = struct.unpack_from(">II", data, offset)
        if included > 10_000_000 or offset + header_size + included > len(data):
            return None
        if header_size == 20:
            ts_us, flags = struct.unpack_from(">QI", data, offset + 8)
        else:
            flags, _drops, ts_us = struct.unpack_from(">IIQ", data, offset + 8)
        if not _plausible_ts(ts_us):
            return None
        payload = data[offset + header_size:offset + header_size + included]
        ts = (ts_us - EPOCH_OFFSET_US) / 1e6
        direction = "rx" if flags & 0x01 else "tx"
        records.append(Record(ts, direction, 0, flags, payload))
        offset += header_size + included
    if offset != len(data):
        return None
    return records


def read_btsnoop(path: str | Path) -> tuple[int, int, list[Record]]:
    """Return (version, datalink, records). Raises ValueError on bad input."""
    data = Path(path).read_bytes()
    if len(data) < 16 or not data.startswith(BTSNOOP_MAGIC):
        raise ValueError("not a btsnoop file (missing btsnoop\\0 magic)")
    version, datalink = struct.unpack_from(">II", data, 8)
    for header_size in (24, 20):
        records = _read_layout(data, 16, header_size)
        if records is not None:
            return version, datalink, [
                Record(rec.ts, rec.direction, datalink, rec.flags, rec.payload)
                for rec in records
            ]
    raise ValueError("no valid btsnoop record layout found (20- or 24-byte header)")


def _h4_length_ok(packet: bytes) -> bool:
    """True when `packet` starts a complete HCI packet of its declared size.

    `packet` includes the H4 type byte, so the length fields are offset by one:
    ACL length is at bytes 3..5, command/SCO at byte 3, event at byte 2.
    """
    if not packet:
        return False
    kind = packet[0]
    if kind == H4_ACL:
        return len(packet) >= 5 and 5 + int.from_bytes(packet[3:5], "little") == len(packet)
    if kind == H4_EVENT:
        return len(packet) >= 3 and 3 + packet[2] == len(packet)
    if kind in (H4_COMMAND, H4_SCO):
        return len(packet) >= 4 and 4 + packet[3] == len(packet)
    return False


def split_hci(record: Record) -> tuple[int, bytes] | None:
    """Return (h4_type, body) for HCI records, None for non-HCI ones.

    Android writes H4 (type byte present) most of the time. USB-typed logs
    either carry the same type byte or rely on the flags field, so both shapes
    are accepted; unknown shapes are skipped rather than guessed.
    """
    payload = record.payload
    if record.datalink == DATALINK_H4:
        return (payload[0], payload[1:]) if payload else None
    if _h4_length_ok(payload):
        return payload[0], payload[1:]
    for skip in (1, 4):
        if len(payload) > skip and _h4_length_ok(payload[skip:]):
            return payload[skip], payload[skip + 1:]
    if record.datalink == DATALINK_USB:
        # flags bit 1: 1 = command/event packet, 0 = ACL
        if record.flags & 0x02:
            return (H4_COMMAND if record.direction == "tx" else H4_EVENT), payload
        return H4_ACL, payload
    return None


# ------------------------------------------------------------------ L2CAP

def l2cap_pdus(records: list[Record]) -> list[tuple[float, str, int, bytes]]:
    """Reassemble ACL fragments into L2CAP PDUs: (ts, direction, cid, payload)."""
    pending: dict[tuple[str, int], bytearray] = {}
    out: list[tuple[float, str, int, bytes]] = []

    for record in records:
        packet = split_hci(record)
        if packet is None:
            continue
        kind, body = packet
        if kind != H4_ACL or len(body) < 4:
            continue
        handle_flags = int.from_bytes(body[0:2], "little")
        length = int.from_bytes(body[2:4], "little")
        chunk = body[4:4 + length]
        if len(chunk) != length:
            continue
        handle = handle_flags & 0x0FFF
        packet_boundary = (handle_flags >> 12) & 0x03
        key = (record.direction, handle)
        buffer = pending.setdefault(key, bytearray())
        if packet_boundary in (0x00, 0x10) and buffer:
            # A new L2CAP PDU started before the previous one completed.
            buffer.clear()
        buffer += chunk

        while len(buffer) >= 4:
            pdu_len = int.from_bytes(buffer[0:2], "little")
            cid = int.from_bytes(buffer[2:4], "little")
            if len(buffer) < 4 + pdu_len:
                break
            pdu = bytes(buffer[4:4 + pdu_len])
            del buffer[:4 + pdu_len]
            out.append((record.ts, record.direction, cid, pdu))
    return out


def _signalling_cids(pdus: list[tuple[float, str, int, bytes]]) -> set[tuple[str, int]]:
    """Resolve the two endpoints of every L2CAP channel carrying PSM 3.

    L2CAP CIDs are per endpoint: the requester's SCID is the CID it *receives*
    on, and the responder's DCID is the CID it receives on. In a btsnoop file
    that means the host sends on the responder's DCID and receives on its own
    SCID. Pairing the connection request with its response is what makes the
    difference between reading SPP and reading AVDTP.
    """
    requests: dict[int, str] = {}
    wanted: set[tuple[str, int]] = set()
    for _ts, direction, cid, payload in pdus:
        if cid != ACL_CIDS or len(payload) < 4:
            continue
        code = payload[0]
        if code == 0x02 and len(payload) >= 8:      # connection request
            psm = int.from_bytes(payload[4:6], "little")
            scid = int.from_bytes(payload[6:8], "little")
            if psm == RFCOMM_PSM:
                requests[scid] = direction
        elif code == 0x03 and len(payload) >= 12:   # connection response
            dcid = int.from_bytes(payload[4:6], "little")
            scid = int.from_bytes(payload[6:8], "little")
            requester = requests.get(scid)
            if requester == "tx":
                wanted.update({("tx", dcid), ("rx", scid)})
            elif requester == "rx":
                wanted.update({("rx", scid), ("tx", dcid)})
    return wanted


# ------------------------------------------------------------------ RFCOMM

def scan_frames(stream: bytes) -> list[Frame]:
    """Extract checksum-valid AT frames from a noisy RFCOMM byte stream."""
    return [frame for frame, _start, _total in _scan_spans(stream)]


def _scan_spans(stream: bytes) -> list[tuple[Frame, int, int]]:
    """Like scan_frames(), but also returns (frame, start_offset, end_offset)."""
    spans: list[tuple[Frame, int, int]] = []
    index = 0
    while True:
        start = stream.find(b"AT", index)
        if start < 0:
            return spans
        if start + 6 > len(stream):
            return spans
        length = stream[start + 4]
        total = 6 + length
        if start + total > len(stream):
            index = start + 1
            continue
        raw = stream[start:start + total]
        payload = raw[5:5 + length]
        if checksum(length, payload) != raw[5 + length]:
            index = start + 1
            continue
        spans.append((Frame(raw[2], raw[3], payload, raw, True), start, start + total))
        index = start + total


def extract_events(records: list[Record]) -> list[Event]:
    """Return every AT frame in capture order, with direction and timestamp."""
    pdus = l2cap_pdus(records)
    if not pdus:
        return []
    rfcomm = _signalling_cids(pdus)
    dynamic = {(direction, cid) for _ts, direction, cid, _p in pdus if cid >= 0x0040}
    # Per direction: trust the signalling map when it resolved something,
    # otherwise scan every dynamic channel. Captures frequently contain one
    # direction only, so a global fallback would hide the other side.
    resolved = {direction for direction, _cid in rfcomm}
    channels = {key for key in dynamic
                if key in rfcomm or key[0] not in resolved}

    streams: dict[tuple[str, int], bytearray] = {}
    segments: dict[tuple[str, int], list[tuple[int, float]]] = {}
    for ts, direction, cid, payload in pdus:
        key = (direction, cid)
        if key not in channels:
            continue
        buffer = streams.setdefault(key, bytearray())
        buffer += payload
        segments.setdefault(key, []).append((len(buffer), ts))

    events: list[Event] = []
    for key, stream in streams.items():
        ends = [end for end, _ts in segments[key]]
        for frame, _start, end in _scan_spans(bytes(stream)):
            position = bisect_left(ends, end)        # PDU that completes it
            ts = segments[key][min(position, len(ends) - 1)][1]
            events.append(Event(ts, key[0], key[1], frame))
    events.sort(key=lambda event: event.ts)
    return events


# ------------------------------------------------------------------ output

def _utc(ts: float) -> str:
    import datetime
    if ts <= 0:
        return "-"
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).isoformat(
        timespec="milliseconds")


def _event_json(event: Event, base: float) -> dict:
    return {
        "ts_unix": round(event.ts, 6),
        "ts_utc": _utc(event.ts),
        "t_rel_s": round(event.ts - base, 6),
        "direction": event.direction,
        "cid": event.cid,
        "major": event.frame.model,
        "cmd": event.frame.cmd,
        "payload": hx(event.frame.payload),
        "raw": hx(event.frame.raw),
        "checksum_ok": event.frame.ok,
        "label": describe(event.frame, inbound=event.direction == "rx"),
    }


def summarise(events: list[Event]) -> str:
    if not events:
        return "no AT frames found"
    counts = Counter((event.direction, event.frame.model, event.frame.cmd)
                     for event in events)
    lines = [f"frames: {len(events)} "
             f"(tx {sum(1 for e in events if e.direction == 'tx')}, "
             f"rx {sum(1 for e in events if e.direction == 'rx')})"]
    for (direction, model, cmd), count in sorted(
            counts.items(), key=lambda item: (item[0][0], item[0][2], item[0][1])):
        sample = next(event.frame for event in events
                      if event.direction == direction
                      and event.frame.model == model and event.frame.cmd == cmd)
        label = describe(sample, inbound=direction == "rx") or "-"
        lines.append(f"  {direction}  m={model:02x} c={cmd:02x}  "
                     f"{count:>4}x  {label}")
    return "\n".join(lines)


def render(events: list[Event], show_raw: bool = True, base: float | None = None) -> str:
    if not events:
        return "no AT frames found"
    base = events[0].ts if base is None else base
    lines = []
    for event in events:
        arrow = "app -> spk" if event.direction == "tx" else "spk -> app"
        note = describe(event.frame, inbound=event.direction == "rx")
        payload = hx(event.frame.payload)
        line = (f"[+{event.ts - base:9.3f}s] {arrow}  "
                f"m={event.frame.model:02x} c={event.frame.cmd:02x} "
                f"len={len(event.frame.payload)} p=[{payload}]")
        if note:
            line += f"  ; {note}"
        if show_raw:
            line += f"  raw=[{hx(event.frame.raw)}]"
        lines.append(line)
    return "\n".join(lines)


def analyze(path: str, as_json: bool, direction: str | None,
            cmd: int | None, show_raw: bool) -> int:
    try:
        version, datalink, records = read_btsnoop(path)
    except (OSError, ValueError) as exc:
        print(f"{path}: {exc}", file=sys.stderr)
        return 1

    events = extract_events(records)
    if direction:
        events = [event for event in events if event.direction == direction]
    if cmd is not None:
        events = [event for event in events if event.frame.cmd == cmd]

    if as_json:
        base = events[0].ts if events else 0.0
        print(json.dumps({
            "file": str(path),
            "btsnoop_version": version,
            "datalink": datalink,
            "records": len(records),
            "frames": len(events),
            "events": [_event_json(event, base) for event in events],
        }, indent=2))
        return 0

    print(f"file       {path}")
    print(f"btsnoop    version {version}, datalink {datalink}, "
          f"{len(records)} records")
    if records:
        print(f"time       {_utc(records[0].ts)} .. {_utc(records[-1].ts)}")
    print(render(events, show_raw=show_raw))
    print()
    print(summarise(events))
    return 0


# ------------------------------------------------------------------ CLI

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Extract LG XBOOM AT frames from an Android btsnoop capture.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Protocol and provenance: PROTOCOL.md. Plan: PLAN.md.")
    parser.add_argument("file", help="btsnoop_hci.log or bugreport extract")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument("--direction", choices=("tx", "rx"),
                        help="only frames sent by the app (tx) or by the speaker (rx)")
    parser.add_argument("--cmd", type=lambda text: int(text, 0),
                        help="only this command byte (e.g. 0x02)")
    parser.add_argument("--no-raw", action="store_true", help="hide the raw hex")
    return parser


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "analyze":
        argv = argv[1:]
    return analyze(*_parse(build_parser().parse_args(argv)))


def _parse(args: argparse.Namespace):
    return args.file, args.json, args.direction, args.cmd, not args.no_raw


if __name__ == "__main__":
    raise SystemExit(main())
