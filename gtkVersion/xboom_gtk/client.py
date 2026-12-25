"""High-level client over libxboom_ffi.

Threading contract:
  - connect() is blocking and is meant to run on a worker thread;
  - poll_events(), snapshot() and send_*() are called from the GTK thread;
  - the C facade never calls back into Python, so no GIL hand-off is needed
    from the reader thread.

The UI must stop calling into a Client before close() if a connect worker is
still running. tests and the window follow that rule.
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass

from . import ffi
from .state import Snapshot, from_c_state


class ClientError(RuntimeError):
    def __init__(self, code: int, message: str, system_error: int = 0):
        super().__init__(message)
        self.code = code
        self.message = message
        self.system_error = system_error

    @classmethod
    def from_error(cls, error: ffi.Error) -> "ClientError":
        return cls(int(error.code), ffi.decode(error.message),
                   int(error.system_error))


@dataclass(frozen=True)
class FrameEvent:
    kind: int
    direction: int
    model: int
    cmd: int
    checksum_ok: bool
    frame_kind: int
    subtype: int | None
    label: str
    payload: bytes
    raw: bytes
    io_status: int
    system_error: int

    @property
    def is_frame(self) -> bool:
        return self.kind == ffi.XB_EVENT_FRAME


class Client:
    def __init__(self, library: ctypes.CDLL | None = None):
        self._lib = library or ffi.get_lib()
        self._ptr = self._lib.xb_client_new()
        if not self._ptr:
            raise ClientError(ffi.XB_ERR_INTERNAL,
                              "could not allocate the native client")
        self._channel = 0

    # -- lifecycle -----------------------------------------------------

    def close(self) -> None:
        pointer, self._ptr = self._ptr, None
        if not pointer:
            return
        try:
            self._lib.xb_client_disconnect(pointer)
        finally:
            self._lib.xb_client_free(pointer)
        self._channel = 0

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass

    def __enter__(self) -> "Client":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    # -- connection ----------------------------------------------------

    def connect(self, address: str, *, channel: int = 0,
                scan_all: bool = False, connect_timeout: float = 3.0,
                probe_timeout: float = 1.5, model: int = 7,
                volume_state: int = 0x1E, volume_max: int = 30,
                keepalive: float = 3.0) -> None:
        if self._ptr is None:
            raise ClientError(ffi.XB_ERR_INVALID_ARGUMENT, "client is closed")

        error = ffi.Error()
        result = self._lib.xb_client_connect(
            self._ptr,
            address.encode("utf-8"),
            int(channel),
            1 if scan_all else 0,
            max(1, int(round(connect_timeout * 1000))),
            max(1, int(round(probe_timeout * 1000))),
            int(model) & 0xFF,
            int(volume_state) & 0xFF,
            int(volume_max),
            max(1, int(round(keepalive * 1000))),
            ctypes.byref(error),
        )
        if result != ffi.XB_OK:
            raise ClientError.from_error(error)
        self._channel = int(self._lib.xb_client_channel(self._ptr))

    def disconnect(self) -> None:
        if self._ptr is not None:
            self._lib.xb_client_disconnect(self._ptr)
            self._channel = 0

    def connected(self) -> bool:
        if self._ptr is None:
            return False
        return bool(self._lib.xb_client_connected(self._ptr))

    @property
    def channel(self) -> int:
        return self._channel

    # -- state and events ---------------------------------------------

    def snapshot(self) -> Snapshot:
        if self._ptr is None:
            return Snapshot()
        raw = ffi.State()
        self._lib.xb_client_snapshot(self._ptr, ctypes.byref(raw))
        return from_c_state(raw)

    def poll_events(self, limit: int = 500) -> list[FrameEvent]:
        events: list[FrameEvent] = []
        if self._ptr is None:
            return events
        raw = ffi.Event()
        for _ in range(max(0, limit)):
            if not self._lib.xb_client_poll_event(self._ptr,
                                                  ctypes.byref(raw)):
                break
            events.append(
                FrameEvent(
                    kind=int(raw.kind),
                    direction=int(raw.direction),
                    model=int(raw.model),
                    cmd=int(raw.cmd),
                    checksum_ok=bool(raw.checksum_ok),
                    frame_kind=int(raw.frame_kind),
                    subtype=int(raw.subtype) if raw.has_subtype else None,
                    label=ffi.decode(raw.label),
                    payload=bytes(raw.payload[: raw.payload_len]),
                    raw=bytes(raw.raw[: raw.raw_len]),
                    io_status=int(raw.io_status),
                    system_error=int(raw.system_error),
                )
            )
        return events

    def dropped_events(self) -> int:
        if self._ptr is None:
            return 0
        return int(self._lib.xb_client_dropped_events(self._ptr))

    # -- sends ---------------------------------------------------------

    def _check_error(self, code: int, error: ffi.Error) -> None:
        if code != ffi.XB_OK:
            raise ClientError.from_error(error)

    def send_volume(self, level: int) -> None:
        if self._ptr is None:
            raise ClientError(ffi.XB_ERR_NOT_CONNECTED, "not connected")
        error = ffi.Error()
        code = self._lib.xb_client_send_volume(self._ptr, int(level),
                                               ctypes.byref(error))
        self._check_error(code, error)

    def send_command(self, cmd: int, payload: bytes = b"",
                     fixed_major: int | None = None) -> None:
        if self._ptr is None:
            raise ClientError(ffi.XB_ERR_NOT_CONNECTED, "not connected")
        if len(payload) > ffi.XB_MAX_PAYLOAD:
            raise ValueError("payload is longer than 255 bytes")
        array, pointer = ffi.u8_array(payload)
        # `array` must stay alive until the native call returns.
        error = ffi.Error()
        code = self._lib.xb_client_send_command(
            self._ptr,
            int(cmd) & 0xFF,
            pointer,
            len(payload),
            -1 if fixed_major is None else int(fixed_major),
            ctypes.byref(error),
        )
        self._check_error(code, error)

    def send_actions(self, actions) -> None:
        for action in actions:
            self.send_command(action.cmd, action.payload, action.fixed_major)

    def send_full_query(self) -> None:
        if self._ptr is None:
            raise ClientError(ffi.XB_ERR_NOT_CONNECTED, "not connected")
        error = ffi.Error()
        code = self._lib.xb_client_send_full_query(self._ptr,
                                                   ctypes.byref(error))
        self._check_error(code, error)
