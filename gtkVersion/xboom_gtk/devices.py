"""BlueZ device discovery and speaker suggestion.

The parser and ranking are ported from the frozen prototype
(``../prototype/xboom_devices.py``). The name filter mirrors the original
Android app, which only offers bonded/discovered devices whose name starts
with ``LG ``, ``LG-``, ``A501`` or ``xboom``:

  evidence/rea-2026-10-31-device-selection.json
    ev_6efc64024d095ebbd05726b0a5a4aa3537440f55a24cf78b415b54940235d498
      y7.f0.y()          bonded-device filter
    ev_2e90fa4c9846462710bc2dbad5affdb204fe5060b9ea6a2ee45f11dcd0283b0e
      y7.f0.a.onReceive() discovery result filter
    ev_b2ddc932b41752ebd9c4a4f217e1f2b813afbdfc1f1d944d41da4d1e633b7a05
      BTControllerService.X(boolean): last-address preference

The GTK frontend deliberately preselects instead of auto-connecting: the app
opens a link only when the user presses Connect. Pairing is left to BlueZ
(bluetoothctl/Blueman); this module never pairs or trusts a device.

Stdlib only. All subprocess output is parsed in pure functions so tests use
synthetic `bluetoothctl` text and never need a Bluetooth adapter.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass, replace

SPP_UUID = "00001101"
TARGET_PREFIXES = ("LG ", "LG-", "A501", "xboom")
MAC_RE = re.compile(r"^[0-9A-F]{2}(:[0-9A-F]{2}){5}$")
CONTROLLER_RE = re.compile(r"Controller\s+([0-9A-F:]{17})", re.I)


class DeviceError(RuntimeError):
    """Bluetooth stack unavailable or a device cannot be selected."""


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
    def is_target(self) -> bool:
        """Original app's discovery filter, applied case-insensitively."""
        text = self.label.lower()
        return any(text.startswith(prefix.lower())
                   for prefix in TARGET_PREFIXES)

    @property
    def is_lg(self) -> bool:
        text = f"{self.name} {self.alias}".lower()
        return (self.is_target or "xboom" in text or "lg-" in text
                or text.startswith("lg "))

    @property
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

    @property
    def descriptor(self) -> str:
        tags = ", ".join(self.tags) or "known"
        return f"{self.label} — {self.addr} ({tags})"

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
                   "bonded", "trusted", "blocked", "connected"):
            fields[key] = value.strip()
    return fields


def parse_adapter(text: str) -> Adapter:
    match = CONTROLLER_RE.search(text)
    addr = match.group(1).upper() if match else ""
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
        paired=info.get("paired", "").lower() == "yes"
        or info.get("bonded", "").lower() == "yes",
        trusted=info.get("trusted", "").lower() == "yes",
        connected=info.get("connected", "").lower() == "yes",
        has_spp=any(SPP_UUID in uuid for uuid in info.get("uuids", [])),
        icon=info.get("icon", ""),
    )


# ------------------------------------------------------------------ BlueZ IO

def _run(args: list[str], timeout: float = 4.0) -> str:
    exe = shutil.which("bluetoothctl")
    if exe is None:
        raise DeviceError("bluetoothctl not found in PATH (install BlueZ)")
    try:
        process = subprocess.run(
            [exe, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise DeviceError(f"bluetoothctl {args[0]} failed: {exc}") from exc
    output = process.stdout or ""
    if process.returncode != 0 and not output.strip():
        detail = (process.stderr or "").strip() or "unknown error"
        raise DeviceError(f"bluetoothctl {args[0]} failed: {detail}")
    return output


def list_devices(runner=_run) -> tuple[Adapter, list[Device]]:
    """Return (adapter, known devices). Raises DeviceError on BlueZ failure."""
    adapter = parse_adapter(runner(["show"]))
    if not adapter.addr:
        raise DeviceError(
            "no Bluetooth adapter found (is bluetoothd running?)")

    known = parse_devices(runner(["devices"]))
    connected = {
        addr for addr, _name in parse_devices(runner(["devices", "Connected"]))
    }
    found: list[Device] = []
    for addr, name in known:
        try:
            info = parse_info(runner(["info", addr]))
        except DeviceError:
            info = {}
        device = device_from_info(addr, name, info)
        if addr in connected and not device.connected:
            device = replace(device, connected=True)
        found.append(device)
    return adapter, found


def scan(seconds: int = 8, runner=_run) -> str:
    """Run a classic discovery for `seconds`; pairing is not attempted."""
    seconds = max(1, min(30, int(seconds)))
    return runner(["--timeout", str(seconds), "scan", "on"],
                  timeout=seconds + 3.0)


def discover(scan_first: bool = False, seconds: int = 8,
             runner=_run) -> tuple[Adapter, list[Device]]:
    if scan_first:
        scan(seconds, runner=runner)
    return list_devices(runner=runner)


# ------------------------------------------------------------------ ranking

def tier(device: Device) -> int:
    """Lower is better; mirrors the prototype's ranking."""
    if device.connected and device.has_spp and device.is_target:
        return 0
    if device.connected and device.has_spp:
        return 1
    if device.paired and device.has_spp and device.is_target:
        return 2
    if device.paired and device.has_spp:
        return 3
    if device.connected and device.icon == "audio-card":
        return 4
    if device.paired and device.icon == "audio-card":
        return 5
    if device.paired:
        return 6
    if device.is_target:
        return 7
    return 8


def score(device: Device) -> int:
    points = 0
    points += 100 if device.connected else 0
    points += 40 if device.has_spp else 0
    points += 30 if device.is_target else 0
    points += 10 if device.paired else 0
    points += 5 if device.trusted else 0
    points += 5 if device.icon == "audio-card" else 0
    return points


def rank(devices: list[Device]) -> list[Device]:
    return sorted(devices,
                  key=lambda device: (tier(device), -score(device),
                                      device.label.lower()))


def recommended(devices: list[Device],
                last_address: str | None = None) -> Device | None:
    """Best single candidate; the last address wins within the top tier."""
    if not devices:
        return None
    ranked = rank(devices)
    best = ranked[0]
    if not (best.is_target or best.has_spp
            or best.icon == "audio-card"):
        return None
    last = normalise_mac(last_address or "")
    if last:
        for device in ranked:
            if device.addr == last and tier(device) == tier(best):
                return device
    return best


def find(devices: list[Device], value: str) -> list[Device]:
    """Match a MAC, an exact name/alias, or a unique name substring."""
    addr = normalise_mac(value)
    if addr:
        exact = [device for device in devices if device.addr == addr]
        return exact or [Device(addr)]
    text = value.strip().lower()
    if not text:
        return []
    exact = [device for device in devices
             if text in (device.name.lower(), device.alias.lower(),
                         device.label.lower())]
    if exact:
        return exact
    return [device for device in devices
            if text in device.name.lower() or text in device.alias.lower()]
