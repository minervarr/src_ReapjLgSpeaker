"""Pure protocol helpers exposed by the C facade."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass

from . import ffi

MAX_FRAME = ffi.XB_MAX_FRAME


@dataclass(frozen=True)
class AtlasRow:
    cmd: int
    name: str
    payload: str
    feature: str
    source: str
    note: str
    major_policy: int
    fixed_major: int
    evidence: int

    @property
    def channel_text(self) -> str:
        if self.major_policy == 1:
            return f"0x{self.fixed_major:02x}"
        return "device"

    @property
    def evidence_text(self) -> str:
        return "observed" if self.evidence == 1 else "static"

    @property
    def title(self) -> str:
        return f"0x{self.cmd:02x}  {self.name}"

    @property
    def subtitle(self) -> str:
        return f"{self.feature} · {self.channel_text} · {self.evidence_text}"

    @property
    def search_text(self) -> str:
        return " ".join((
            self.name, self.feature, f"{self.cmd:02x}", self.payload,
            self.source, self.note,
        )).lower()

    @property
    def details(self) -> str:
        lines = [
            f"command: 0x{self.cmd:02x}",
            f"channel: {self.channel_text}",
            f"payload: {self.payload or '(empty)'}",
            f"feature: {self.feature or 'unknown'}",
            f"evidence: {self.evidence_text}",
            f"source: {self.source or 'unknown'}",
        ]
        if self.note:
            lines.append(f"note: {self.note}")
        return "\n".join(lines)


def read_atlas() -> list[AtlasRow]:
    library = ffi.get_lib()
    rows: list[AtlasRow] = []
    for index in range(library.xb_atlas_outbound_count()):
        info = ffi.CommandInfo()
        if not library.xb_atlas_outbound_row(index, ctypes.byref(info)):
            continue
        rows.append(
            AtlasRow(
                cmd=int(info.cmd),
                name=ffi.decode(info.name),
                payload=ffi.decode(info.payload),
                feature=ffi.decode(info.feature),
                source=ffi.decode(info.source),
                note=ffi.decode(info.note),
                major_policy=int(info.major_policy),
                fixed_major=int(info.fixed_major),
                evidence=int(info.evidence),
            )
        )
    return rows


def build_frame(model: int, cmd: int, payload: bytes = b"") -> bytes:
    library = ffi.get_lib()
    out = (ffi.c_uint8 * MAX_FRAME)()
    length = ffi.c_size_t()
    array, pointer = ffi.u8_array(payload)
    result = library.xb_frame_build(model, cmd, pointer, len(payload), out,
                                    len(out), ctypes.byref(length))
    if result != ffi.XB_OK:
        raise ValueError(f"frame build failed with code {result}")
    return bytes(out[: length.value])


def classify_frame(raw: bytes, direction: int = ffi.XB_OUTBOUND):
    library = ffi.get_lib()
    classification = ffi.Classification()
    array = (ffi.c_uint8 * len(raw)).from_buffer_copy(raw) if raw else None
    pointer = (ctypes.cast(array, ctypes.POINTER(ffi.c_uint8))
               if array is not None else None)
    result = library.xb_classify(pointer, len(raw), direction,
                                 ctypes.byref(classification))
    if result != ffi.XB_OK:
        raise ValueError(f"classification failed with code {result}")
    return ffi.decode(classification.label), int(classification.kind)


def risk(cmd: int, payload: bytes = b"") -> tuple[bool, str]:
    library = ffi.get_lib()
    reason = ctypes.create_string_buffer(ffi.XB_MAX_ERROR)
    array, pointer = ffi.u8_array(payload)
    risky = library.xb_risk(cmd, pointer, len(payload), reason, len(reason))
    del array
    return bool(risky), ffi.decode(reason.value)
