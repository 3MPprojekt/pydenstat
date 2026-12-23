"""The simulated bootloader (SPEC §4.11, §7)."""

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import msgpack

from denstat.errors import ParameterError, ProtocolError
from denstat.firmware import HEADER_SIZE, FirmwareHeader
from denstat.framing import FrameDecoder
from denstat.protocol import ErrorCode, MsgType, decode_map, encode_message
from denstat.sim import ed25519
from denstat.sim.firmware import TEST_FW_KEY_ID, TEST_FW_PUBLIC_KEY
from denstat.sim.unit import SimUnit

MAX_IMAGE_SIZE = 88_064  # 86 KB of flash for header and payload
CHUNK_SIZE = 2048


class _Nack(Exception):
    def __init__(self, code: ErrorCode, msg: str) -> None:
        super().__init__(msg)
        self.code = code


@dataclass
class _Install:
    header: FirmwareHeader
    received: int = 0


def _cal_format(blob: bytes | None) -> int | None:
    """Return the format of a stored calibration, None without a readable one."""
    try:
        body = msgpack.unpackb(msgpack.unpackb(blob)["body"]) if blob else None
        return int(body["format"]) if isinstance(body, dict) else None
    except (KeyError, TypeError, ValueError, msgpack.UnpackException):
        return None


class SimLoader:
    """Simulated bootloader: consumes and produces raw protocol bytes.

    Parameters
    ----------
    unit : SimUnit
        The device whose flash it writes.
    identity : dict
        ``model``, ``hw_rev``, ``variant`` and ``serial`` of the device.
    send : callable
        Called with the bytes of each frame sent to the host.
    reset : callable
        Called after `LDR_BOOT` was answered: the device starts its firmware.
    """

    def __init__(
        self,
        unit: SimUnit,
        identity: dict[str, str],
        send: Callable[[bytes], None],
        reset: Callable[[], None],
    ) -> None:
        self._unit, self._identity = unit, identity
        self._send, self._reset = send, reset
        self._decoder = FrameDecoder()
        self._install: _Install | None = None
        self._handlers: dict[int, Callable[[dict[str, Any]], tuple[MsgType, dict[str, Any]]]] = {
            MsgType.GET_INFO: lambda _: (MsgType.LDR_INFO, self.info()),
            MsgType.PING: lambda _: (MsgType.ACK, {}),
            MsgType.LDR_BEGIN: self._on_begin,
            MsgType.LDR_CHUNK: self._on_chunk,
            MsgType.LDR_END: self._on_end,
            MsgType.LDR_BOOT: self._on_boot,
        }

    def info(self) -> dict[str, Any]:
        """Return the ``LDR_INFO`` payload."""
        unit = self._unit
        return {
            "loader_version": "1.0.0",
            **self._identity,
            "app_valid": unit.app_valid,
            "app_version": unit.fw_version,
            "min_version": unit.min_version,
            "pending": unit.pending_counter is not None,
            "max_image_size": MAX_IMAGE_SIZE,
            "chunk_size": CHUNK_SIZE,
            "reason": unit.reason,
        }

    def receive(self, data: bytes) -> None:
        """Process bytes sent by the host."""
        for frame in self._decoder.feed(data):
            handler = self._handlers.get(frame.header.type)
            boot = False
            try:
                if handler is None:
                    raise _Nack(ErrorCode.UNKNOWN_TYPE, f"type 0x{frame.header.type:02X}")
                try:
                    payload = decode_map(frame.payload)
                except ProtocolError as exc:
                    raise _Nack(ErrorCode.BAD_FRAME, str(exc)) from exc
                reply_type, reply = handler(payload)
                boot = frame.header.type == MsgType.LDR_BOOT
            except _Nack as exc:
                reply_type, reply = MsgType.NACK, {"code": int(exc.code), "msg": str(exc)}
            self._send(encode_message(reply_type, frame.header.seq, reply))
            if boot:
                self._unit.in_loader = False
                self._unit.start_firmware()
                self._reset()

    def disconnect(self) -> None:
        """Forget an install in progress, as the host went away; it stays incomplete."""
        self._install = None

    def _on_begin(self, payload: dict[str, Any]) -> tuple[MsgType, dict[str, Any]]:
        self._install = None
        raw = payload.get("header")
        if not isinstance(raw, bytes) or len(raw) != HEADER_SIZE:
            raise _Nack(ErrorCode.BAD_PARAM, "header")
        try:
            header = FirmwareHeader.from_bytes(raw)
        except ParameterError as exc:
            raise _Nack(ErrorCode.BAD_PARAM, str(exc)) from exc
        if header.key_id != TEST_FW_KEY_ID:
            raise _Nack(ErrorCode.BAD_SIGNATURE, "unknown key")
        if not ed25519.verify(TEST_FW_PUBLIC_KEY, header.signed, header.signature):
            raise _Nack(ErrorCode.BAD_SIGNATURE, "the signature is not valid")
        identity = self._identity
        problem = header.mismatch(identity["model"], identity["hw_rev"], identity["variant"])
        if problem:
            raise _Nack(ErrorCode.WRONG_DEVICE, problem)
        if header.security_counter < self._unit.security_counter:
            raise _Nack(
                ErrorCode.DOWNGRADE, f"the device runs at least {self._unit.min_version or '?'}"
            )
        cal_format = _cal_format(self._unit.calibration)
        if cal_format is not None and not (
            header.min_cal_format <= cal_format <= header.max_cal_format
        ):
            raise _Nack(
                ErrorCode.WRONG_DEVICE,
                f"this firmware cannot read the calibration (format {cal_format})",
            )
        if HEADER_SIZE + header.payload_size > MAX_IMAGE_SIZE:
            raise _Nack(ErrorCode.OUT_OF_RANGE, f"image: at most {MAX_IMAGE_SIZE} bytes")
        # Erase: from now on the device stays in the bootloader until an image is complete.
        self._unit.app_valid = False
        self._unit.reason = "invalid"
        self._install = _Install(header)
        self._digest = hashlib.sha256()
        return MsgType.ACK, {}

    def _on_chunk(self, payload: dict[str, Any]) -> tuple[MsgType, dict[str, Any]]:
        install = self._install
        if install is None:
            raise _Nack(ErrorCode.BAD_STATE, "no install was begun")
        offset, data = payload.get("offset"), payload.get("data")
        if not isinstance(data, bytes) or not 0 < len(data) <= CHUNK_SIZE:
            raise _Nack(ErrorCode.BAD_PARAM, "data")
        if offset != install.received or isinstance(offset, bool):
            self._install = None
            raise _Nack(ErrorCode.BAD_STATE, f"offset: expected {install.received}")
        if install.received + len(data) > install.header.payload_size:
            self._install = None
            raise _Nack(ErrorCode.OUT_OF_RANGE, "data: beyond payload_size")
        install.received += len(data)
        self._digest.update(data)
        return MsgType.ACK, {}

    def _on_end(self, _: dict[str, Any]) -> tuple[MsgType, dict[str, Any]]:
        install, self._install = self._install, None
        if install is None or install.received != install.header.payload_size:
            raise _Nack(ErrorCode.BAD_STATE, "the image is incomplete")
        if self._digest.digest() != install.header.payload_sha256:
            raise _Nack(ErrorCode.BAD_PARAM, "payload_sha256 does not match")
        unit = self._unit
        unit.app_valid, unit.fw_version = True, install.header.version
        unit.pending_counter = install.header.security_counter
        unit.reason = "requested"
        return MsgType.ACK, {"version": install.header.version}

    def _on_boot(self, _: dict[str, Any]) -> tuple[MsgType, dict[str, Any]]:
        if not self._unit.app_valid:
            raise _Nack(ErrorCode.BAD_STATE, "no valid firmware is installed")
        return MsgType.ACK, {}
