"""Message types and payload codecs (SPEC §4.2 to §4.7)."""

import logging
import struct
from collections.abc import Mapping
from dataclasses import dataclass
from enum import IntEnum, IntFlag
from typing import Any

import msgpack
import numpy as np
import numpy.typing as npt

from denstat.errors import ProtocolError, UnknownColumnError
from denstat.framing import Frame, encode_frame, is_vendor_type

_log = logging.getLogger("denstat")


class MsgType(IntEnum):
    """Message types (SPEC §4.3)."""

    # Host to device
    GET_INFO = 0x01
    GET_STATUS = 0x02
    PING = 0x03
    CELL = 0x10
    MANUAL_SET = 0x11
    READ = 0x12
    METHOD_LOAD = 0x20
    RUN = 0x21
    ABORT = 0x22
    IO_SET = 0x30
    IO_GET = 0x31
    TRIGGER_CFG = 0x32
    MUX_SELECT = 0x33
    GET_TEMPS = 0x40
    CAL_READ = 0x41
    CAL_WRITE_BEGIN = 0x42
    CAL_WRITE_CHUNK = 0x43
    CAL_WRITE_END = 0x44
    ENTER_LOADER = 0x50
    # Host to bootloader (SPEC §4.11); the bootloader also answers GET_INFO and PING
    LDR_BEGIN = 0x60
    LDR_CHUNK = 0x61
    LDR_END = 0x62
    LDR_BOOT = 0x63
    # Device to host
    ACK = 0x81
    NACK = 0x82
    INFO = 0x83
    STATUS = 0x84
    READING = 0x85
    IO_STATE = 0x86
    TEMPS = 0x87
    CAL_DATA = 0x88
    LDR_INFO = 0x89
    DATA = 0x90
    EIS_POINT = 0x91
    EVENT = 0x92
    DONE = 0x93
    LOG = 0x9F

    @property
    def is_reply(self) -> bool:
        """Whether messages of this type answer a request and echo its ``seq``."""
        return 0x81 <= self <= 0x8F


class ErrorCode(IntEnum):
    """Error codes in ``NACK`` (SPEC §4.7)."""

    BAD_FRAME = 1
    UNKNOWN_TYPE = 2
    BAD_PARAM = 3
    OUT_OF_RANGE = 4
    BUSY = 5
    NOT_LOADED = 6
    UNSUPPORTED = 7
    HW_FAULT = 8
    OVERTEMP = 9
    CAL_INVALID = 10
    BAD_SIGNATURE = 11
    WRONG_DEVICE = 12
    FLASH_ERROR = 13
    DOWNGRADE = 14
    BAD_STATE = 15
    CAL_WITHDRAWN = 16


class PointFlag(IntFlag):
    """Bits of the ``flags`` field in ``DATA`` and ``READING`` (SPEC §4.5)."""

    CURRENT_OVERLOAD = 1 << 0
    POTENTIAL_RANGE = 1 << 1
    COMPLIANCE = 1 << 2
    RANGE_CHANGED = 1 << 3
    TRIGGER_IN = 1 << 4
    EXCLUDED = 1 << 5


class SampleTag(IntEnum):
    """Values of the ``tag`` column (SPEC §5.1.3)."""

    NONE = 0
    PULSE = 1
    BASE = 2


# --- MessagePack payloads -----------------------------------------------------------


def _numpy_to_python(obj: object) -> object:
    """Convert NumPy scalars and arrays, which MessagePack cannot encode."""
    if isinstance(obj, np.generic):
        return obj.item()
    if isinstance(obj, np.ndarray):
        return obj.tolist()
    raise TypeError(f"cannot encode {type(obj).__name__}")


def encode_map(payload: Mapping[str, Any] | None = None) -> bytes:
    """Encode a control message payload.

    Parameters
    ----------
    payload : mapping, optional
        Map with string keys. ``None`` or an empty map is encoded as zero bytes.

    Returns
    -------
    bytes
        MessagePack data. Floats are encoded as float64.

    Raises
    ------
    ProtocolError
        If a value cannot be represented.
    """
    if not payload:
        return b""
    try:
        data: bytes = msgpack.packb(dict(payload), default=_numpy_to_python)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ProtocolError(f"cannot encode payload: {exc}") from exc
    return data


def decode_map(data: bytes) -> dict[str, Any]:
    """Decode a control message payload.

    Parameters
    ----------
    data : bytes
        MessagePack data; zero bytes are treated as an empty map.

    Returns
    -------
    dict
        The decoded map.

    Raises
    ------
    ProtocolError
        If `data` is not exactly one MessagePack map with string keys.
    """
    if not data:
        return {}
    try:
        payload = msgpack.unpackb(data)
    except (ValueError, RecursionError, msgpack.UnpackException) as exc:
        raise ProtocolError(f"invalid MessagePack payload: {exc}") from exc
    if not isinstance(payload, dict):
        raise ProtocolError(f"payload is a {type(payload).__name__}, expected a map")
    if not all(isinstance(key, str) for key in payload):
        raise ProtocolError("payload has non-string keys")
    return payload


# --- DATA blocks --------------------------------------------------------------------


@dataclass(frozen=True)
class Column:
    """Definition of a DATA column.

    Attributes
    ----------
    id : int
        Column id in the block header.
    name : str
        Column name.
    dtype : str
        One of the dtype names in SPEC §4.6.1, e.g. ``"float32"``.
    unit : str
        SI unit, empty if dimensionless.
    """

    id: int
    name: str
    dtype: str
    unit: str = ""


_WIRE_DTYPES: dict[str, np.dtype[Any]] = {
    "float32": np.dtype("<f4"),
    "float64": np.dtype("<f8"),
    "uint8": np.dtype("u1"),
    "uint16": np.dtype("<u2"),
    "uint32": np.dtype("<u4"),
    "int8": np.dtype("i1"),
    "int16": np.dtype("<i2"),
    "int32": np.dtype("<i4"),
}

ColumnTable = Mapping[int, Column]

STANDARD_COLUMNS: ColumnTable = {
    col.id: col
    for col in (
        Column(0, "t", "float64", "s"),
        Column(1, "E", "float32", "V"),
        Column(2, "I", "float32", "A"),
        Column(3, "E_set", "float32", "V"),
        Column(4, "I_set", "float32", "A"),
        Column(5, "E_ce", "float32", "V"),
        Column(6, "current_range", "uint8"),
        Column(7, "flags", "uint16"),
        Column(8, "cycle", "uint16"),
        Column(9, "I_fwd", "float32", "A"),
        Column(10, "I_rev", "float32", "A"),
        Column(11, "Q", "float64", "C"),
        Column(12, "segment", "uint16"),
        Column(13, "loop", "uint16"),
        Column(14, "tag", "uint8"),
    )
}


def column_table(announced: Mapping[str, Any] | None = None) -> ColumnTable:
    """Combine the standard columns with those announced by the device.

    Parameters
    ----------
    announced : mapping, optional
        The ``INFO.columns`` map. Unusable entries are ignored with a warning.

    Returns
    -------
    mapping of int to Column
        All columns that can be decoded.
    """
    table = dict(STANDARD_COLUMNS)
    names = {col.name for col in table.values()}
    for key, spec in (announced or {}).items():
        try:
            col = Column(int(key), spec["name"], spec["dtype"], spec.get("unit", ""))
            valid = (
                15 <= col.id <= 255
                and col.id not in table
                and isinstance(col.name, str)
                and col.name not in names
                and col.dtype in _WIRE_DTYPES
            )
        except (AttributeError, KeyError, TypeError, ValueError):
            valid = False
        if not valid:
            _log.warning("ignoring invalid column announcement %r: %r", key, spec)
            continue
        table[col.id] = col
        names.add(col.name)
    return table


@dataclass(frozen=True)
class DataBlock:
    """A decoded DATA block.

    Attributes
    ----------
    method_id : int
        Method that produced the data.
    block_index : int
        Running block number; gaps mean lost data.
    columns : dict of str to ndarray
        Column data by name, in wire order.
    """

    method_id: int
    block_index: int
    columns: dict[str, npt.NDArray[Any]]


_BLOCK_HEADER = struct.Struct("<HIHB")


def encode_data_block(
    method_id: int,
    block_index: int,
    columns: Mapping[str, npt.ArrayLike],
    table: ColumnTable = STANDARD_COLUMNS,
) -> bytes:
    """Encode the payload of a ``DATA`` message.

    Parameters
    ----------
    method_id, block_index : int
        Block header fields.
    columns : mapping of str to array_like
        Equally long 1-D columns by name; converted to the dtype in `table`.
    table : mapping of int to Column, optional
        Known columns.

    Returns
    -------
    bytes
        The packed block.

    Raises
    ------
    ProtocolError
        If a column is unknown, the shapes or values do not fit or a header field is out of range.
    """
    by_name = {col.name: col for col in table.values()}
    ids = bytearray()
    parts: list[bytes] = []
    n_points: int | None = None
    for name, values in columns.items():
        if name not in by_name:
            raise ProtocolError(f"unknown column {name!r}")
        col = by_name[name]
        try:
            array = np.asarray(values, dtype=_WIRE_DTYPES[col.dtype])
        except (TypeError, ValueError, OverflowError) as exc:
            raise ProtocolError(f"invalid values for column {name!r}: {exc}") from exc
        if array.ndim != 1 or n_points not in (None, array.size):
            raise ProtocolError("columns must be 1-D and equally long")
        n_points = array.size
        ids.append(col.id)
        parts.append(array.tobytes())
    try:
        header = _BLOCK_HEADER.pack(method_id, block_index, n_points or 0, len(ids))
    except struct.error as exc:
        raise ProtocolError(f"invalid DATA header: {exc}") from exc
    return b"".join([header, bytes(ids), *parts])


def decode_data_block(data: bytes, table: ColumnTable = STANDARD_COLUMNS) -> DataBlock:
    """Decode the payload of a ``DATA`` message.

    Parameters
    ----------
    data : bytes
        The packed block.
    table : mapping of int to Column, optional
        Known columns, from `column_table`.

    Returns
    -------
    DataBlock
        The block; arrays are writable copies in native byte order.

    Raises
    ------
    UnknownColumnError
        If a column id is not in `table`.
    ProtocolError
        If the length does not match the header or a column id is repeated.
    """
    if len(data) < _BLOCK_HEADER.size:
        raise ProtocolError(f"DATA block too short: {len(data)} bytes")
    method_id, block_index, n_points, n_cols = _BLOCK_HEADER.unpack_from(data)
    offset = _BLOCK_HEADER.size + n_cols
    ids = data[_BLOCK_HEADER.size : offset]
    if len(ids) != n_cols:
        raise ProtocolError("DATA block truncated in column ids")
    if len(set(ids)) != n_cols:
        raise ProtocolError("DATA block has repeated column ids")
    for col_id in ids:
        if col_id not in table:
            raise UnknownColumnError(method_id, block_index, col_id)
    cols = [table[col_id] for col_id in ids]
    expected = offset + n_points * sum(_WIRE_DTYPES[col.dtype].itemsize for col in cols)
    if len(data) != expected:
        raise ProtocolError(f"DATA block is {len(data)} bytes, expected {expected}")

    columns: dict[str, npt.NDArray[Any]] = {}
    for col in cols:
        dtype = _WIRE_DTYPES[col.dtype]
        wire = np.frombuffer(data, dtype=dtype, count=n_points, offset=offset)
        columns[col.name] = wire.astype(dtype.newbyteorder("="))
        offset += wire.nbytes
    return DataBlock(method_id, block_index, columns)


# --- Messages -----------------------------------------------------------------------


@dataclass(frozen=True)
class Message:
    """A decoded message.

    Attributes
    ----------
    type : MsgType
        Message type.
    seq : int
        Sequence number from the header.
    payload : dict or DataBlock
        A `DataBlock` for ``DATA``, a map for every other type.
    """

    type: MsgType
    seq: int
    payload: dict[str, Any] | DataBlock


def encode_message(msg_type: MsgType, seq: int, payload: Mapping[str, Any] | None = None) -> bytes:
    """Encode a control message as a complete frame.

    Parameters
    ----------
    msg_type : MsgType
        Any type except ``DATA``; for that, see `encode_data_block`.
    seq : int
        Sequence number, 0 to 65535.
    payload : mapping, optional
        Message payload.

    Returns
    -------
    bytes
        The bytes to write to the transport.

    Raises
    ------
    ProtocolError
        If the message cannot be encoded.
    """
    if msg_type == MsgType.DATA:
        raise ProtocolError("DATA payloads are packed blocks, not maps")
    return encode_frame(msg_type, seq, encode_map(payload))


def decode_message(frame: Frame, table: ColumnTable = STANDARD_COLUMNS) -> Message | None:
    """Decode the payload of a received frame.

    Parameters
    ----------
    frame : Frame
        The received frame.
    table : mapping of int to Column, optional
        Known DATA columns, from `column_table`.

    Returns
    -------
    Message or None
        ``None`` if the message type is reserved for vendors or unknown.

    Raises
    ------
    ProtocolError
        If the payload is malformed.
    """
    raw_type = frame.header.type
    if is_vendor_type(raw_type):
        _log.debug("ignoring vendor message type 0x%02X", raw_type)
        return None
    try:
        msg_type = MsgType(raw_type)
    except ValueError:
        _log.warning("dropped message of unknown type 0x%02X", raw_type)
        return None
    if msg_type == MsgType.DATA:
        return Message(msg_type, frame.header.seq, decode_data_block(frame.payload, table))
    return Message(msg_type, frame.header.seq, decode_map(frame.payload))
