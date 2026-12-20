"""Frame codec: COBS, CRC-16/CCITT-FALSE and the frame header (SPEC §4.1).

A frame on the wire is ``COBS(header | payload | crc16) 0x00``.
"""

import binascii
import logging
import struct
from dataclasses import dataclass

from denstat.errors import ProtocolError

_log = logging.getLogger("denstat")

PROTOCOL_VERSION = 1
MAX_FRAME_SIZE = 4096
"""Maximum decoded frame size in bytes, including header and CRC."""

FLAG_MORE_FRAGMENTS = 0x01
"""Header flag bit0; reserved and unused in protocol version 1."""

_HEADER = struct.Struct("<BBHB")
_CRC = struct.Struct("<H")
HEADER_SIZE = _HEADER.size
MAX_PAYLOAD_SIZE = MAX_FRAME_SIZE - HEADER_SIZE - _CRC.size

# COBS adds at most one code byte per started run of 254 bytes.
_MAX_ENCODED_SIZE = MAX_FRAME_SIZE + MAX_FRAME_SIZE // 254 + 1


def is_vendor_type(msg_type: int) -> bool:
    """Return whether `msg_type` is in the reserved vendor range ``0xE0-0xFF``."""
    return 0xE0 <= msg_type <= 0xFF


def crc16(data: bytes) -> int:
    """Compute the CRC-16/CCITT-FALSE checksum.

    Polynomial 0x1021, initial value 0xFFFF, no reflection, no final XOR.

    Parameters
    ----------
    data : bytes
        Input data.

    Returns
    -------
    int
        The 16-bit checksum.
    """
    return binascii.crc_hqx(data, 0xFFFF)


def cobs_encode(data: bytes) -> bytes:
    """COBS-encode `data`, without the frame delimiter.

    Parameters
    ----------
    data : bytes
        Arbitrary input data.

    Returns
    -------
    bytes
        Encoded data containing no zero bytes. No trailing ``0x01`` code is emitted
        if the data ends on a full run of 254 non-zero bytes.
    """
    out = bytearray()
    runs = data.split(b"\x00")
    for i, run in enumerate(runs):
        is_last = i == len(runs) - 1
        while len(run) >= 254:
            out.append(0xFF)
            out += run[:254]
            run = run[254:]
            if not run and is_last:
                return bytes(out)
        out.append(len(run) + 1)
        out += run
    return bytes(out)


def cobs_decode(data: bytes) -> bytes:
    """Decode COBS data, given without the frame delimiter.

    Parameters
    ----------
    data : bytes
        Encoded data.

    Returns
    -------
    bytes
        The original data.

    Raises
    ------
    ProtocolError
        If `data` is empty, contains a zero byte or is truncated.
    """
    if not data:
        raise ProtocolError("empty COBS data")
    if 0 in data:
        raise ProtocolError("zero byte in COBS data")
    out = bytearray()
    pos = 0
    while pos < len(data):
        code = data[pos]
        end = pos + code
        if end > len(data):
            raise ProtocolError("truncated COBS data")
        out += data[pos + 1 : end]
        if code != 0xFF and end < len(data):
            out.append(0)
        pos = end
    return bytes(out)


@dataclass(frozen=True)
class Header:
    """Frame header.

    Attributes
    ----------
    type : int
        Message type (SPEC §4.3).
    seq : int
        Sequence number, 0 to 65535.
    flags : int
        Header flags; see `FLAG_MORE_FRAGMENTS`.
    ver : int
        Protocol version.
    """

    type: int
    seq: int
    flags: int = 0
    ver: int = PROTOCOL_VERSION


@dataclass(frozen=True)
class Frame:
    """A decoded frame: header and raw payload."""

    header: Header
    payload: bytes = b""


def pack_header(header: Header) -> bytes:
    """Pack a header into its 5-byte little-endian form.

    Raises
    ------
    ProtocolError
        If a field is out of range.
    """
    try:
        return _HEADER.pack(header.ver, header.type, header.seq, header.flags)
    except struct.error as exc:
        raise ProtocolError(f"invalid header {header}: {exc}") from exc


def unpack_header(data: bytes) -> Header:
    """Unpack the header at the start of `data`.

    The version is not checked, so callers can report a mismatch.

    Raises
    ------
    ProtocolError
        If `data` is shorter than a header.
    """
    if len(data) < HEADER_SIZE:
        raise ProtocolError(f"header too short: {len(data)} bytes")
    ver, msg_type, seq, flags = _HEADER.unpack_from(data)
    return Header(type=msg_type, seq=seq, flags=flags, ver=ver)


def encode_frame(msg_type: int, seq: int, payload: bytes = b"") -> bytes:
    """Build a complete frame, including the trailing delimiter.

    Parameters
    ----------
    msg_type : int
        Message type. Vendor types (``0xE0-0xFF``) are refused.
    seq : int
        Sequence number, 0 to 65535.
    payload : bytes, optional
        Encoded payload, at most `MAX_PAYLOAD_SIZE` bytes.

    Returns
    -------
    bytes
        The bytes to write to the transport.

    Raises
    ------
    ProtocolError
        If the type is reserved, a field is out of range or the payload is too large.
    """
    if is_vendor_type(msg_type):
        raise ProtocolError(f"message type 0x{msg_type:02X} is reserved for vendor commands")
    if len(payload) > MAX_PAYLOAD_SIZE:
        raise ProtocolError(f"payload of {len(payload)} bytes exceeds {MAX_PAYLOAD_SIZE} bytes")
    body = pack_header(Header(msg_type, seq)) + payload
    return cobs_encode(body + _CRC.pack(crc16(body))) + b"\x00"


def decode_frame(data: bytes) -> Frame:
    """Decode one frame, given without its delimiter.

    The protocol version is not checked; see `unpack_header`.

    Raises
    ------
    ProtocolError
        If the COBS data is invalid, the size is out of bounds or the CRC is wrong.
    """
    raw = cobs_decode(data)
    if len(raw) < HEADER_SIZE + _CRC.size:
        raise ProtocolError(f"frame too short: {len(raw)} bytes")
    if len(raw) > MAX_FRAME_SIZE:
        raise ProtocolError(f"frame too long: {len(raw)} bytes")
    body = raw[: -_CRC.size]
    (received,) = _CRC.unpack_from(raw, len(body))
    computed = crc16(body)
    if received != computed:
        raise ProtocolError(f"bad CRC: received 0x{received:04X}, computed 0x{computed:04X}")
    return Frame(unpack_header(body), body[HEADER_SIZE:])


class FrameDecoder:
    """Incremental decoder turning a byte stream into frames.

    Invalid frames are dropped with a warning; decoding resumes at the next delimiter.

    Attributes
    ----------
    foreign_version : int or None
        Version of the last intact frame dropped for its unsupported protocol version.
    """

    def __init__(self) -> None:
        self.foreign_version: int | None = None
        self._buffer = bytearray()
        self._overflow = False

    def feed(self, data: bytes) -> list[Frame]:
        """Add received bytes and return the frames they complete.

        Parameters
        ----------
        data : bytes
            Received bytes; may contain any part of one or several frames.

        Returns
        -------
        list of Frame
            Valid, unfragmented frames of the supported protocol version.
        """
        frames = []
        *complete, rest = data.split(b"\x00")
        for part in complete:
            self._append(part)
            frame = self._finish()
            if frame is not None:
                frames.append(frame)
        self._append(rest)
        return frames

    def _append(self, part: bytes) -> None:
        """Buffer `part`, discarding everything once the frame is too long."""
        if not self._overflow:
            self._buffer += part
            if len(self._buffer) > _MAX_ENCODED_SIZE:
                self._overflow = True
                self._buffer.clear()

    def _finish(self) -> Frame | None:
        """Decode and clear the buffered frame."""
        data, overflow = bytes(self._buffer), self._overflow
        self._buffer.clear()
        self._overflow = False
        if overflow:
            _log.warning("dropped frame: too long")
            return None
        if not data:
            return None
        try:
            frame = decode_frame(data)
        except ProtocolError as exc:
            _log.warning("dropped frame: %s", exc)
            return None
        if frame.header.ver != PROTOCOL_VERSION:
            self.foreign_version = frame.header.ver
            _log.warning("dropped frame: unsupported protocol version %d", frame.header.ver)
            return None
        if frame.header.flags & FLAG_MORE_FRAGMENTS:
            _log.warning("dropped frame: fragmentation is not supported")
            return None
        return frame
