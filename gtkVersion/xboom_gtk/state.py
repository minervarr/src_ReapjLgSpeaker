"""Snapshot view of xboom::SessionState for the UI."""

from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Mapping

from . import ffi


@dataclass(frozen=True)
class Jellybean:
    speed: int
    beat: int
    color: int


@dataclass(frozen=True)
class Snapshot:
    model: int = 7
    volume_state: int = 0x1E
    volume_max: int = 30
    peer_id: int | None = None
    firmware: tuple[int, int] | None = None
    last_volume: int | None = None
    reported_volume: int | None = None
    eq_preset: int | None = None
    lighting_theme: int | None = None
    lighting_mood: int | None = None
    jellybean: Jellybean | None = None
    mood_supported: bool | None = None
    rx_count: int = 0
    tx_count: int = 0
    state_block: bytes | None = None
    eq_block: bytes | None = None
    dual_play_block: bytes | None = None
    lighting_supported: tuple[int, ...] | None = None
    lighting_blocks: Mapping[int, bytes] = field(default_factory=dict)
    lighting_colors: Mapping[int, bytes] = field(default_factory=dict)
    mood_list: tuple[int, ...] | None = None

    @property
    def firmware_text(self) -> str:
        if self.firmware is None:
            return "unknown"
        return f"{self.firmware[0]}.{self.firmware[1]}"

    @property
    def volume_text(self) -> str:
        if self.reported_volume is not None:
            return str(self.reported_volume)
        if self.last_volume is not None:
            return str(self.last_volume)
        return "unknown"


def _block(flag: int, block: ffi.Block) -> bytes | None:
    if not flag:
        return None
    return bytes(block.data[: block.len])


def _map_entries(entries, count: int) -> Mapping[int, bytes]:
    result = {}
    for index in range(min(count, ffi.XB_MAX_MAP_ENTRIES)):
        entry = entries[index]
        result[int(entry.key)] = bytes(entry.data[: entry.len])
    return MappingProxyType(result)


def from_c_state(state: ffi.State) -> Snapshot:
    if state.struct_size != ffi.ctypes.sizeof(ffi.State):
        raise ValueError(
            f"xb_state ABI mismatch: C {state.struct_size}, "
            f"Python {ffi.ctypes.sizeof(ffi.State)}")

    peer_id = int(state.peer_id) if state.has_peer_id else None
    firmware = (
        (int(state.firmware_major), int(state.firmware_minor))
        if state.has_firmware
        else None
    )
    jellybean = (
        Jellybean(int(state.jellybean_speed), int(state.jellybean_beat),
                  int(state.jellybean_color))
        if state.has_jellybean
        else None
    )
    mood_supported = (
        bool(state.mood_supported) if state.has_mood_supported else None
    )

    support = _block(state.has_lighting_supported, state.lighting_supported)
    mood_list = _block(state.has_mood_list, state.mood_list)

    return Snapshot(
        model=int(state.model),
        volume_state=int(state.volume_state),
        volume_max=int(state.volume_max),
        peer_id=peer_id,
        firmware=firmware,
        last_volume=int(state.last_volume) if state.has_last_volume else None,
        reported_volume=(
            int(state.reported_volume) if state.has_reported_volume else None
        ),
        eq_preset=int(state.eq_preset) if state.has_eq_preset else None,
        lighting_theme=(
            int(state.lighting_theme) if state.has_lighting_theme else None
        ),
        lighting_mood=(
            int(state.lighting_mood) if state.has_lighting_mood else None
        ),
        jellybean=jellybean,
        mood_supported=mood_supported,
        rx_count=int(state.rx_count),
        tx_count=int(state.tx_count),
        state_block=_block(state.has_state_block, state.state_block),
        eq_block=_block(state.has_eq_block, state.eq_block),
        dual_play_block=_block(state.has_dual_play_block,
                               state.dual_play_block),
        lighting_supported=tuple(support) if support is not None else None,
        lighting_blocks=_map_entries(state.lighting_blocks,
                                     state.lighting_block_count),
        lighting_colors=_map_entries(state.lighting_colors,
                                     state.lighting_color_count),
        mood_list=tuple(mood_list) if mood_list is not None else None,
    )
