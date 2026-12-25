#!/usr/bin/env python3
"""BlueZ device discovery and speaker selection for the XBOOM CLI.

BlueZ is the source of truth: `bluetoothctl` lists the same devices Blueman
shows. This module parses that output, ranks candidates (connected + SPP +
LG/XBOOM first), remembers the last used speaker, and resolves either a MAC or
a name.

Stdlib only. `bluetoothctl` is invoked without a shell; parsing is isolated in
pure functions so tests never need Bluetooth.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, replace
from pathlib import Path

SPP_UUID = "00001101"
MAC_RE = re.compile(r"^[0-9A-F]{2}(:[0-9A-F]{2}){5}$")
CONTROLLER_RE = re.compile(r"Controller\s+([0-9A-F:]{17})", re.I)


class DeviceError(RuntimeError):
    """Bluetooth stack unavailable or the selection is ambiguous."""


@dataclass(frozen=True)
class Adapter:
    addr: str = ""
    name: str = ""
    powered: bool = False


@dataclass(frozen=True)
class Device:
    addr: str
    name: str = ""
    alias: str = ""
    paired: bool = False
    trusted: bool = False
    connected: bool = False
    has_spp: bool = False
    icon: str = ""

    @property
    def label(self) -> str:
        return self.alias or self.name or "(no name)"

    @property
    def is_lg(self) -> bool:
        text = f"{self.name} {self.alias}".lower()
        return "xboom" in text or text.startswith("lg-") or " lg-" in text

    def tags(self) -> list[str]:
        tags = []
        if self.connected:
            tags.append("connected")
        if self.paired:
            tags.append("paired")
        if self.trusted:
            tags.append("trusted")
        if self.has_spp:
            tags.append("SPP")
        if self.icon:
            tags.append(self.icon)
        return tags

    def as_json(self) -> dict:
        return {
            "addr": self.addr,
            "name": self.name,
            "alias": self.alias,
            "paired": self.paired,
            "trusted": self.trusted,
            "connected": self.connected,
            "has_spp": self.has_spp,
            "icon": self.icon,
        }


# ------------------------------------------------------------------ parsing

def is_mac(text: str) -> bool:
    return bool(MAC_RE.match(text.upper()))


def normalise_mac(text: str) -> str:
    cleaned = text.strip().replace("-", ":").upper()
    return cleaned if is_mac(cleaned) else ""


def parse_devices(text: str) -> list[tuple[str, str]]:
    """Parse `bluetoothctl devices` into (MAC, name) pairs."""
    found: list[tuple[str, str]] = []
    for line in text.splitlines():
        parts = line.strip().split(maxsplit=2)
        if len(parts) >= 2 and parts[0] == "Device":
            addr = normalise_mac(parts[1])
            if addr:
                name = parts[2].strip() if len(parts) > 2 else ""
                found.append((addr, name))
    return found


def parse_info(text: str) -> dict:
    """Parse `bluetoothctl info MAC` into a flat dict plus `uuids`."""
    fields: dict = {"uuids": []}
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("UUID:"):
            fields["uuids"].append(line)
            continue
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip().lower()
        if key in ("device", "name", "alias", "class", "icon", "paired",
                   "trusted", "blocked", "connected"):
            fields[key] = value.strip()
    return fields


def parse_adapter(text: str) -> Adapter:
    addr = ""
    match = CONTROLLER_RE.search(text)
    if match:
        addr = match.group(1).upper()
    name = ""
    powered = False
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("Name:"):
            name = line.split(":", 1)[1].strip()
        elif line.startswith("Powered:"):
            powered = line.split(":", 1)[1].strip().lower() == "yes"
    return Adapter(addr, name, powered)


def device_from_info(addr: str, fallback_name: str, info: dict) -> Device:
    name = info.get("name", "") or fallback_name
    alias = info.get("alias", "") or name
    return Device(
        addr=addr,
        name=name,
        alias=alias,
        paired=info.get("paired", "").lower() == "yes",
        trusted=info.get("trusted", "").lower() == "yes",
        connected=info.get("connected", "").lower() == "yes",
        has_spp=any(SPP_UUID in uuid for uuid in info.get("uuids", [])),
        icon=info.get("icon", ""),
    )


# ------------------------------------------------------------------ BlueZ io

def _run(args: list[str], timeout: float = 4.0) -> str:
    exe = shutil.which("bluetoothctl")
    if exe is None:
        raise DeviceError("bluetoothctl not found in PATH (install BlueZ)")
    try:
        proc = subprocess.run([exe, *args], capture_output=True, text=True,
                              timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        raise DeviceError(f"bluetoothctl {args[0]} failed: {exc}") from exc
    return proc.stdout


def list_devices(runner=_run) -> tuple[Adapter, list[Device]]:
    """Return (adapter, devices). Raises DeviceError when BlueZ is unavailable."""
    adapter = parse_adapter(runner(["show"]))
    names = parse_devices(runner(["devices"]))
    connected = {addr for addr, _name in parse_devices(runner(["devices", "Connected"]))}
    devices: list[Device] = []
    for addr, name in names:
        info = parse_info(runner(["info", addr]))
        device = device_from_info(addr, name, info)
        if addr in connected and not device.connected:
            device = replace(device, connected=True)
        devices.append(device)
    return adapter, devices


# ------------------------------------------------------------------ ranking

def tier(device: Device) -> int:
    """Lower is better; the order encodes what an XBOOM user wants."""
    if device.connected and device.has_spp and device.is_lg:
        return 0
    if device.connected and device.has_spp:
        return 1
    if device.paired and device.has_spp and device.is_lg:
        return 2
    if device.paired and device.has_spp:
        return 3
    if device.connected and device.icon == "audio-card":
        return 4
    if device.paired and device.icon == "audio-card":
        return 5
    if device.paired:
        return 6
    return 7


def score(device: Device) -> int:
    points = 0
    points += 100 if device.connected else 0
    points += 40 if device.has_spp else 0
    points += 30 if device.is_lg else 0
    points += 10 if device.paired else 0
    points += 5 if device.trusted else 0
    points += 5 if device.icon == "audio-card" else 0
    return points


def rank(devices: list[Device]) -> list[Device]:
    return sorted(devices, key=lambda d: (tier(d), -score(d), d.label.lower()))


def find(devices: list[Device], value: str) -> list[Device]:
    """Match a MAC, an exact name/alias, or a unique name substring."""
    addr = normalise_mac(value)
    if addr:
        exact = [d for d in devices if d.addr == addr]
        return exact or [Device(addr)]
    text = value.strip().lower()
    exact = [d for d in devices
             if text in (d.name.lower(), d.alias.lower(), d.label.lower())]
    if exact:
        return exact
    return [d for d in devices
            if text in d.name.lower() or text in d.alias.lower()]


def prompt_choice(devices: list[Device], recommended: Device,
                  ask=input, write=print) -> Device:
    write("Devices:")
    for index, device in enumerate(devices, 1):
        marker = "*" if device.addr == recommended.addr else " "
        tags = ", ".join(device.tags()) or "-"
        write(f"  {index}{marker} {device.addr}  {device.label}  {tags}")
    while True:
        answer = ask(f"Select device [1-{len(devices)}] (Enter = 1): ").strip()
        if not answer:
            return devices[0]
        if answer.isdigit() and 1 <= int(answer) <= len(devices):
            return devices[int(answer) - 1]
        if is_mac(answer):
            return Device(normalise_mac(answer))
        write("pick a number, or paste a MAC address")


def choose(devices: list[Device], preferred: str | None = None,
           allow_prompt: bool = False, ask=input, write=print) -> Device | None:
    """Pick the best candidate; prompt only when the top tier is ambiguous."""
    if not devices:
        return None
    ranked = rank(devices)
    best = ranked[0]
    if preferred:
        wanted = normalise_mac(preferred) or preferred.lower()
        matches = [d for d in ranked
                   if d.addr == wanted or wanted in (d.name.lower(), d.alias.lower())]
        if matches and tier(matches[0]) == tier(best):
            return matches[0]
    same_tier = [d for d in ranked if tier(d) == tier(best)]
    if len(same_tier) == 1:
        return best
    if allow_prompt:
        return prompt_choice(ranked, best, ask=ask, write=write)
    listing = "; ".join(f"{d.addr} {d.label}" for d in same_tier)
    raise DeviceError(f"multiple candidates ({listing}); pass --addr MAC|name")


# ------------------------------------------------------------------ cache

def state_path() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    return Path(base) / "xboom" / "last_device"


def load_last() -> str | None:
    try:
        text = state_path().read_text().strip()
    except OSError:
        return None
    return normalise_mac(text) or None


def remember(addr: str) -> None:
    path = state_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(normalise_mac(addr) or addr)
    except OSError:
        pass


# ------------------------------------------------------------------ facade

def resolve(value: str | None = None, allow_prompt: bool = False,
            console=None, devices: list[Device] | None = None) -> Device:
    """Resolve --addr (MAC or name) or pick automatically.

    `devices` is injectable for tests; otherwise BlueZ is queried.
    """
    write = console.write if console is not None else print
    value = value or os.environ.get("XBOOM_ADDR") or None
    if devices is None:
        adapter, devices = list_devices()
        if adapter.addr and not adapter.powered:
            raise DeviceError("Bluetooth adapter is powered off; run `bluetoothctl power on`")
    if value:
        matches = find(devices, value)
        if len(matches) == 1:
            chosen = matches[0]
            if chosen.label:
                write(f"using {chosen.addr} {chosen.label}")
            return chosen
        if len(matches) > 1:
            listing = "; ".join(f"{d.addr} {d.label}" for d in matches)
            raise DeviceError(f"{value!r} matches several devices ({listing}); "
                              "use a MAC")
        raise DeviceError(f"no Bluetooth device matches {value!r}")
    chosen = choose(devices, preferred=load_last(), allow_prompt=allow_prompt,
                    ask=(console.ask if hasattr(console, "ask") else input),
                    write=write)
    if chosen is None:
        raise DeviceError("no Bluetooth devices found; pair the speaker first "
                          "or pass --addr MAC|name")
    write(f"using {chosen.addr} {chosen.label}".rstrip())
    return chosen


def format_table(adapter: Adapter, devices: list[Device],
                 selected: str | None = None) -> str:
    lines = []
    if adapter.addr:
        state = "powered" if adapter.powered else "off"
        lines.append(f"adapter  {adapter.addr}  {adapter.name}  {state}")
    else:
        lines.append("adapter  unavailable")
    if not devices:
        lines.append("  (no known devices)")
        return "\n".join(lines)
    width = max(len(d.addr) for d in devices)
    labels = max(len(d.label) for d in devices)
    for device in rank(devices):
        marker = "*" if selected and device.addr == selected else " "
        tags = ", ".join(device.tags()) or "-"
        lines.append(f"  {marker} {device.addr:<{width}}  "
                     f"{device.label:<{labels}}  {tags}")
    return "\n".join(lines)


__all__ = [
    "Adapter",
    "Device",
    "DeviceError",
    "SPP_UUID",
    "choose",
    "find",
    "format_table",
    "is_mac",
    "list_devices",
    "load_last",
    "normalise_mac",
    "parse_adapter",
    "parse_devices",
    "parse_info",
    "prompt_choice",
    "rank",
    "remember",
    "resolve",
    "state_path",
    "tier",
]
