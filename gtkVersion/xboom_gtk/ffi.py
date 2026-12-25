"""ctypes mirror of native/xboom_ffi.h.

Keep the field order and types identical to the C header. tests/test_ffi.py
compares every structure size with xb_sizeof_*() and exercises a frame
round-trip, so an accidental layout change fails before the UI starts.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import sys
from pathlib import Path

from . import profile

XB_FFI_VERSION = 1

XB_MAX_PAYLOAD = 255
XB_MAX_FRAME = 261
XB_MAX_LABEL = 96
XB_MAX_ERROR = 256
XB_MAX_MAP_ENTRIES = 32

# Result codes.
XB_OK = 0
XB_ERR_INVALID_ARGUMENT = 1
XB_ERR_INVALID_ADDRESS = 2
XB_ERR_ALREADY_CONNECTED = 3
XB_ERR_NOT_CONNECTED = 4
XB_ERR_CONNECT = 5
XB_ERR_TRANSPORT = 6
XB_ERR_RISKY_COMMAND = 7
XB_ERR_INTERNAL = 8

# Directions.
XB_OUTBOUND = 0
XB_INBOUND = 1

# Event kinds.
XB_EVENT_FRAME = 0
XB_EVENT_CLOSED = 1
XB_EVENT_ERROR = 2

# xboom::IoStatus values copied into an error event.
XB_IO_OK = 0
XB_IO_TIMEOUT = 1
XB_IO_CLOSED = 2
XB_IO_ERROR = 3

c_uint8 = ctypes.c_uint8
c_uint16 = ctypes.c_uint16
c_uint32 = ctypes.c_uint32
c_uint64 = ctypes.c_uint64
c_int32 = ctypes.c_int32
c_size_t = ctypes.c_size_t


class Error(ctypes.Structure):
    _fields_ = [
        ("code", c_int32),
        ("system_error", c_int32),
        ("message", ctypes.c_char * XB_MAX_ERROR),
    ]


class Block(ctypes.Structure):
    _fields_ = [
        ("len", c_uint16),
        ("data", c_uint8 * XB_MAX_PAYLOAD),
    ]


class MapEntry(ctypes.Structure):
    _fields_ = [
        ("key", c_uint8),
        ("len", c_uint16),
        ("data", c_uint8 * XB_MAX_PAYLOAD),
    ]


class State(ctypes.Structure):
    _fields_ = [
        ("struct_size", c_uint32),
        ("model", c_uint8),
        ("volume_state", c_uint8),
        ("volume_max", c_int32),
        ("has_peer_id", c_int32),
        ("peer_id", c_uint8),
        ("has_firmware", c_int32),
        ("firmware_major", c_uint8),
        ("firmware_minor", c_uint8),
        ("has_last_volume", c_int32),
        ("last_volume", c_int32),
        ("has_reported_volume", c_int32),
        ("reported_volume", c_int32),
        ("has_eq_preset", c_int32),
        ("eq_preset", c_uint8),
        ("has_lighting_theme", c_int32),
        ("lighting_theme", c_uint8),
        ("has_lighting_mood", c_int32),
        ("lighting_mood", c_uint8),
        ("has_jellybean", c_int32),
        ("jellybean_speed", c_uint8),
        ("jellybean_beat", c_uint8),
        ("jellybean_color", c_uint8),
        ("has_mood_supported", c_int32),
        ("mood_supported", c_int32),
        ("rx_count", c_uint64),
        ("tx_count", c_uint64),
        ("has_state_block", c_int32),
        ("state_block", Block),
        ("has_eq_block", c_int32),
        ("eq_block", Block),
        ("has_dual_play_block", c_int32),
        ("dual_play_block", Block),
        ("has_lighting_supported", c_int32),
        ("lighting_supported", Block),
        ("has_mood_list", c_int32),
        ("mood_list", Block),
        ("lighting_block_count", c_int32),
        ("lighting_blocks_truncated", c_int32),
        ("lighting_blocks", MapEntry * XB_MAX_MAP_ENTRIES),
        ("lighting_color_count", c_int32),
        ("lighting_colors_truncated", c_int32),
        ("lighting_colors", MapEntry * XB_MAX_MAP_ENTRIES),
    ]


class Event(ctypes.Structure):
    _fields_ = [
        ("struct_size", c_uint32),
        ("kind", c_int32),
        ("direction", c_int32),
        ("model", c_uint8),
        ("cmd", c_uint8),
        ("checksum_ok", c_uint8),
        ("frame_kind", c_int32),
        ("has_subtype", c_int32),
        ("subtype", c_int32),
        ("io_status", c_int32),
        ("system_error", c_int32),
        ("payload_len", c_uint16),
        ("payload", c_uint8 * XB_MAX_PAYLOAD),
        ("raw_len", c_uint16),
        ("raw", c_uint8 * XB_MAX_FRAME),
        ("label", ctypes.c_char * XB_MAX_LABEL),
    ]


class CommandInfo(ctypes.Structure):
    _fields_ = [
        ("cmd", c_uint8),
        ("major_policy", c_int32),
        ("fixed_major", c_uint8),
        ("evidence", c_int32),
        ("name", ctypes.c_char * 64),
        ("payload", ctypes.c_char * 160),
        ("feature", ctypes.c_char * 48),
        ("source", ctypes.c_char * 160),
        ("note", ctypes.c_char * 192),
    ]


class InboundInfo(ctypes.Structure):
    _fields_ = [
        ("cmd", c_uint8),
        ("name", ctypes.c_char * 64),
        ("note", ctypes.c_char * 192),
    ]


class Classification(ctypes.Structure):
    _fields_ = [
        ("struct_size", c_uint32),
        ("direction", c_int32),
        ("kind", c_int32),
        ("has_subtype", c_int32),
        ("subtype", c_int32),
        ("label", ctypes.c_char * XB_MAX_LABEL),
    ]


def _library_candidates():
    override = os.environ.get(profile.ENV_LIBRARY)
    if override:
        yield Path(override)

    for path in profile.library_candidates(profile.active().name):
        yield path

    found = ctypes.util.find_library("xboom_ffi")
    if found:
        yield Path(found)


def _configure(lib: ctypes.CDLL) -> None:
    lib.xb_ffi_version.restype = c_uint32
    lib.xb_sizeof_state.restype = c_size_t
    lib.xb_sizeof_event.restype = c_size_t
    lib.xb_sizeof_command_info.restype = c_size_t
    lib.xb_sizeof_inbound_info.restype = c_size_t
    lib.xb_sizeof_classification.restype = c_size_t

    lib.xb_address_parse.argtypes = [ctypes.c_char_p, ctypes.c_char_p,
                                     c_size_t]
    lib.xb_address_parse.restype = c_int32

    lib.xb_frame_build.argtypes = [c_uint8, c_uint8,
                                   ctypes.POINTER(c_uint8), c_size_t,
                                   ctypes.POINTER(c_uint8), c_size_t,
                                   ctypes.POINTER(c_size_t)]
    lib.xb_frame_build.restype = c_int32

    lib.xb_parse_frames.argtypes = [ctypes.POINTER(c_uint8), c_size_t, c_int32,
                                    ctypes.POINTER(Event), c_size_t,
                                    ctypes.POINTER(c_size_t)]
    lib.xb_parse_frames.restype = c_int32

    lib.xb_atlas_outbound_count.restype = c_size_t
    lib.xb_atlas_outbound_row.argtypes = [c_size_t,
                                         ctypes.POINTER(CommandInfo)]
    lib.xb_atlas_outbound_row.restype = c_int32
    lib.xb_atlas_find_outbound.argtypes = [c_uint8, c_int32,
                                           ctypes.POINTER(CommandInfo)]
    lib.xb_atlas_find_outbound.restype = c_int32
    lib.xb_atlas_inbound_count.restype = c_size_t
    lib.xb_atlas_inbound_row.argtypes = [c_size_t,
                                        ctypes.POINTER(InboundInfo)]
    lib.xb_atlas_inbound_row.restype = c_int32
    lib.xb_atlas_find_inbound.argtypes = [c_uint8,
                                          ctypes.POINTER(InboundInfo)]
    lib.xb_atlas_find_inbound.restype = c_int32

    lib.xb_classify.argtypes = [ctypes.POINTER(c_uint8), c_size_t, c_int32,
                                ctypes.POINTER(Classification)]
    lib.xb_classify.restype = c_int32

    lib.xb_risk.argtypes = [c_uint8, ctypes.POINTER(c_uint8), c_size_t,
                            ctypes.c_char_p, c_size_t]
    lib.xb_risk.restype = c_int32

    for name in ("xb_lighting_theme_name", "xb_lighting_mood_name",
                 "xb_jellybean_color_name", "xb_mystyle_color_name"):
        function = getattr(lib, name)
        function.argtypes = [c_uint8]
        function.restype = ctypes.c_char_p

    lib.xb_client_new.restype = ctypes.c_void_p
    lib.xb_client_new.argtypes = []
    lib.xb_client_free.argtypes = [ctypes.c_void_p]
    lib.xb_client_free.restype = None

    lib.xb_client_connect.argtypes = [
        ctypes.c_void_p, ctypes.c_char_p, c_int32, c_int32, c_int32, c_int32,
        c_uint8, c_uint8, c_int32, c_int32, ctypes.POINTER(Error)
    ]
    lib.xb_client_connect.restype = c_int32
    lib.xb_client_disconnect.argtypes = [ctypes.c_void_p]
    lib.xb_client_disconnect.restype = None
    lib.xb_client_connected.argtypes = [ctypes.c_void_p]
    lib.xb_client_connected.restype = c_int32
    lib.xb_client_channel.argtypes = [ctypes.c_void_p]
    lib.xb_client_channel.restype = c_int32

    lib.xb_client_snapshot.argtypes = [ctypes.c_void_p,
                                       ctypes.POINTER(State)]
    lib.xb_client_snapshot.restype = None

    lib.xb_client_send_volume.argtypes = [ctypes.c_void_p, c_int32,
                                          ctypes.POINTER(Error)]
    lib.xb_client_send_volume.restype = c_int32
    lib.xb_client_send_command.argtypes = [
        ctypes.c_void_p, c_uint8, ctypes.POINTER(c_uint8), c_size_t, c_int32,
        ctypes.POINTER(Error)
    ]
    lib.xb_client_send_command.restype = c_int32
    lib.xb_client_send_full_query.argtypes = [ctypes.c_void_p,
                                              ctypes.POINTER(Error)]
    lib.xb_client_send_full_query.restype = c_int32

    lib.xb_client_poll_event.argtypes = [ctypes.c_void_p,
                                         ctypes.POINTER(Event)]
    lib.xb_client_poll_event.restype = c_int32
    lib.xb_client_dropped_events.argtypes = [ctypes.c_void_p]
    lib.xb_client_dropped_events.restype = c_uint64


_LIB: ctypes.CDLL | None = None
_LIB_PATH: Path | None = None


def get_lib() -> ctypes.CDLL:
    global _LIB, _LIB_PATH
    if _LIB is not None:
        return _LIB

    errors = []
    for candidate in _library_candidates():
        try:
            library = ctypes.CDLL(str(candidate))
            _configure(library)
        except (OSError, AttributeError) as exc:
            errors.append(f"{candidate}: {exc}")
            continue
        _LIB = library
        _LIB_PATH = Path(candidate)
        return library

    hint = ("Build it first:\n"
            "  cd gtkVersion\n"
            "  cmake --preset release && cmake --build --preset release\n"
            "  (or --preset debug for the debug build)")
    detail = ("\n".join(errors) + "\n") if errors else ""
    raise RuntimeError(
        "libxboom_ffi.so was not found. Set XB_FFI_LIB to its path.\n"
        f"{detail}{hint}")


def loaded_path() -> Path | None:
    """Path of the shared object that get_lib() loaded, if any."""
    return _LIB_PATH


def decode(value: bytes | None) -> str:
    if not value:
        return ""
    return value.decode("utf-8", errors="replace")


def u8_array(data: bytes):
    """Return (array, pointer) for a bytes payload; (None, None) when empty."""
    if not data:
        return None, None
    array = (c_uint8 * len(data)).from_buffer_copy(data)
    return array, ctypes.cast(array, ctypes.POINTER(c_uint8))


def main() -> int:
    library = get_lib()
    print(f"libxboom_ffi version {library.xb_ffi_version()}")
    print(f"sizeof(xb_state) = {library.xb_sizeof_state()} "
          f"(ctypes {ctypes.sizeof(State)})")
    print(f"sizeof(xb_event) = {library.xb_sizeof_event()} "
          f"(ctypes {ctypes.sizeof(Event)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
