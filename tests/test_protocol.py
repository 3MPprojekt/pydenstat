"""Payload codec tests. Expected bytes are written out by hand."""

import logging
from typing import Any

import numpy as np
import pytest

from denstat.errors import ProtocolError, UnknownColumnError
from denstat.framing import Frame, FrameDecoder, Header
from denstat.protocol import (
    STANDARD_COLUMNS,
    DataBlock,
    MsgType,
    PointFlag,
    column_table,
    decode_data_block,
    decode_map,
    decode_message,
    encode_data_block,
    encode_map,
    encode_message,
)

MAP_VECTORS: list[tuple[dict[str, Any], str]] = [
    ({"on": True}, "81 a2 6f 6e c3"),
    ({"channel": None}, "81 a7 63 68 61 6e 6e 65 6c c0"),
    ({"t": 1.5}, "81 a1 74 cb 3f f8 00 00 00 00 00 00"),
    ({"code": 5, "msg": "busy"}, "82 a4 63 6f 64 65 05 a3 6d 73 67 a4 62 75 73 79"),
    ({"dout": [True, False]}, "81 a4 64 6f 75 74 92 c3 c2"),
    ({"unit": "Ω"}, "81 a4 75 6e 69 74 a2 ce a9"),
]

# (name, values, little-endian bytes) for every standard column, in id order
COLUMN_VECTORS: list[tuple[str, list[float], str]] = [
    ("t", [0.0, 0.5], "00 00 00 00 00 00 00 00  00 00 00 00 00 00 e0 3f"),
    ("E", [1.5, -0.5], "00 00 c0 3f  00 00 00 bf"),
    ("I", [1.0, -1.0], "00 00 80 3f  00 00 80 bf"),
    ("E_set", [0.25, 0.5], "00 00 80 3e  00 00 00 3f"),
    ("I_set", [2.0, 4.0], "00 00 00 40  00 00 80 40"),
    ("E_ce", [-2.0, 8.0], "00 00 00 c0  00 00 00 41"),
    ("current_range", [0, 3], "00 03"),
    ("flags", [0x0001, 0x0128], "01 00  28 01"),
    ("cycle", [1, 0x1234], "01 00  34 12"),
    ("I_fwd", [0.125, 1.0], "00 00 00 3e  00 00 80 3f"),
    ("I_rev", [0.0, -0.25], "00 00 00 00  00 00 80 be"),
    ("Q", [1.0, -2.0], "00 00 00 00 00 00 f0 3f  00 00 00 00 00 00 00 c0"),
    ("segment", [0, 65535], "00 00  ff ff"),
    ("loop", [2, 3], "02 00  03 00"),
    ("tag", [1, 2], "01 02"),
]
STANDARD_DTYPES = [
    "float64",
    "float32",
    "float32",
    "float32",
    "float32",
    "float32",
    "uint8",
    "uint16",
    "uint16",
    "float32",
    "float32",
    "float64",
    "uint16",
    "uint16",
    "uint8",
]

# method_id 0x0102, block_index 0x01020304, 2 points
HEADER_2_POINTS = "02 01  04 03 02 01  02 00"


def block(ids: str, body: str) -> bytes:
    id_bytes = bytes.fromhex(ids)
    return bytes.fromhex(HEADER_2_POINTS) + bytes([len(id_bytes)]) + id_bytes + bytes.fromhex(body)


# --- MessagePack --------------------------------------------------------------------


@pytest.mark.parametrize(("payload", "encoded"), MAP_VECTORS)
def test_map_vectors(payload: dict[str, Any], encoded: str) -> None:
    assert encode_map(payload) == bytes.fromhex(encoded)
    assert decode_map(bytes.fromhex(encoded)) == payload


def test_empty_map() -> None:
    assert encode_map() == encode_map({}) == b""
    assert decode_map(b"") == decode_map(b"\x80") == {}


def test_map_accepts_numpy_values() -> None:
    payload = {"a": np.int64(3), "b": np.float32(0.5), "c": np.array([1, 2])}
    assert decode_map(encode_map(payload)) == {"a": 3, "b": 0.5, "c": [1, 2]}


@pytest.mark.parametrize("value", [object(), 2**64])
def test_map_encode_invalid(value: object) -> None:
    with pytest.raises(ProtocolError):
        encode_map({"x": value})


@pytest.mark.parametrize(
    "data",
    [
        "81 a2 6f",  # truncated
        "81 a2 6f 6e c3 c3",  # trailing byte
        "93 01 02 03",  # not a map
        "81 01 02",  # integer key
        "81 c4 01 61 02",  # bytes key
        "81 a1 ff 02",  # invalid UTF-8
        "c1",  # never used in MessagePack
    ],
)
def test_map_decode_invalid(data: str) -> None:
    with pytest.raises(ProtocolError):
        decode_map(bytes.fromhex(data))


# --- DATA blocks --------------------------------------------------------------------


def test_standard_column_table() -> None:
    assert list(STANDARD_COLUMNS) == list(range(15))
    assert [c.name for c in STANDARD_COLUMNS.values()] == [name for name, _, _ in COLUMN_VECTORS]
    assert [c.dtype for c in STANDARD_COLUMNS.values()] == STANDARD_DTYPES


@pytest.mark.parametrize("col_id", range(15))
def test_single_column_vectors(col_id: int) -> None:
    name, values, body = COLUMN_VECTORS[col_id]
    data = block(f"{col_id:02x}", body)
    decoded = decode_data_block(data)
    assert (decoded.method_id, decoded.block_index) == (0x0102, 0x01020304)
    assert list(decoded.columns) == [name]
    assert decoded.columns[name].tolist() == values
    assert decoded.columns[name].dtype == np.dtype(STANDARD_DTYPES[col_id])
    assert encode_data_block(0x0102, 0x01020304, {name: values}) == data


def test_all_columns_vector() -> None:
    data = block(bytes(range(15)).hex(), "".join(body for _, _, body in COLUMN_VECTORS))
    values = {name: vals for name, vals, _ in COLUMN_VECTORS}
    decoded = decode_data_block(data)
    assert {name: col.tolist() for name, col in decoded.columns.items()} == values
    assert encode_data_block(0x0102, 0x01020304, values) == data


def test_column_order_follows_the_block() -> None:
    decoded = decode_data_block(block("06 02", "00 03  00 00 80 3f  00 00 80 bf"))
    assert list(decoded.columns) == ["current_range", "I"]
    assert decoded.columns["I"].tolist() == [1.0, -1.0]


@pytest.mark.parametrize(
    ("dtype", "values", "body"),
    [
        ("float32", [1.5, -0.5], "00 00 c0 3f  00 00 00 bf"),
        ("float64", [0.0, 0.5], "00 00 00 00 00 00 00 00  00 00 00 00 00 00 e0 3f"),
        ("uint8", [0, 255], "00 ff"),
        ("uint16", [1, 0x1234], "01 00  34 12"),
        ("uint32", [1, 0x12345678], "01 00 00 00  78 56 34 12"),
        ("int8", [-1, 127], "ff 7f"),
        ("int16", [-2, 0x1234], "fe ff  34 12"),
        ("int32", [-2, 0x12345678], "fe ff ff ff  78 56 34 12"),
    ],
)
def test_announced_column_dtypes(dtype: str, values: list[float], body: str) -> None:
    table = column_table({"200": {"name": "T_cell", "dtype": dtype, "unit": "°C"}})
    data = block("c8", body)
    decoded = decode_data_block(data, table)
    assert decoded.columns["T_cell"].tolist() == values
    assert decoded.columns["T_cell"].dtype == np.dtype(dtype)
    assert encode_data_block(0x0102, 0x01020304, {"T_cell": values}, table) == data


def test_unknown_column_reports_the_block() -> None:
    with pytest.raises(UnknownColumnError, match="unknown column id 200") as excinfo:
        decode_data_block(block("00 c8", "00" * 24))
    err = excinfo.value
    assert (err.method_id, err.block_index, err.column_id) == (0x0102, 0x01020304, 200)


def test_column_announcements() -> None:
    assert column_table() == STANDARD_COLUMNS
    table = column_table({"15": {"name": "P", "dtype": "float32"}})  # future standard id
    assert table[15].name == "P"
    assert table[15].unit == ""


@pytest.mark.parametrize(
    ("key", "spec"),
    [
        ("1", {"name": "X", "dtype": "float64"}),  # must not override a standard column
        ("256", {"name": "X", "dtype": "uint8"}),
        ("abc", {"name": "X", "dtype": "uint8"}),
        ("200", {"name": "X", "dtype": "complex64"}),
        ("200", {"name": "X", "dtype": ["uint8"]}),
        ("200", {"name": "E", "dtype": "float32"}),  # name already taken
        ("200", {"name": 5, "dtype": "float32"}),
        ("200", {"dtype": "float32"}),
        ("200", "float32"),
    ],
)
def test_invalid_announcements_are_ignored(
    key: str, spec: object, caplog: pytest.LogCaptureFixture
) -> None:
    assert column_table({key: spec}) == STANDARD_COLUMNS
    assert "ignoring invalid column" in caplog.text


def test_zero_points() -> None:
    data = bytes.fromhex("01 00  00 00 00 00  00 00  02 00 01")
    decoded = decode_data_block(data)
    assert [col.size for col in decoded.columns.values()] == [0, 0]
    assert encode_data_block(1, 0, {"t": [], "E": []}) == data


def test_decoded_arrays_are_writable() -> None:
    decoded = decode_data_block(block("06", "00 03"))
    decoded.columns["current_range"][0] = 2


@pytest.mark.parametrize(
    "data",
    [
        b"",
        bytes.fromhex(HEADER_2_POINTS),  # no column count
        bytes.fromhex(HEADER_2_POINTS + "03 00 01"),  # column ids truncated
        block("06", "00"),  # data truncated
        block("06", "00 03 00"),  # trailing byte
        block("06 06", "00 03 00 03"),  # repeated id
    ],
)
def test_malformed_blocks(data: bytes) -> None:
    with pytest.raises(ProtocolError) as excinfo:
        decode_data_block(data)
    assert not isinstance(excinfo.value, UnknownColumnError)


@pytest.mark.parametrize(
    ("method_id", "columns"),
    [
        (1, {"nope": [1]}),
        (1, {"t": [1, 2], "E": [1]}),
        (1, {"t": [[1, 2]]}),
        (1, {"t": ["x"]}),
        (65536, {"t": [1]}),
    ],
)
def test_encode_block_invalid(method_id: int, columns: dict[str, Any]) -> None:
    with pytest.raises(ProtocolError):
        encode_data_block(method_id, 0, columns)


# --- Messages -----------------------------------------------------------------------


def test_message_vector() -> None:
    wire = bytes.fromhex("05 01 10 34 12 08 81 a2 6f 6e c3 64 3a 00")
    assert encode_message(MsgType.CELL, 0x1234, {"on": True}) == wire
    (frame,) = FrameDecoder().feed(wire)
    message = decode_message(frame)
    assert message is not None
    assert (message.type, message.seq, message.payload) == (MsgType.CELL, 0x1234, {"on": True})


def test_data_message() -> None:
    message = decode_message(Frame(Header(0x90, 9), block("06", "00 03")))
    assert message is not None
    assert isinstance(message.payload, DataBlock)
    assert message.payload.columns["current_range"].tolist() == [0, 3]
    with pytest.raises(ProtocolError):
        encode_message(MsgType.DATA, 9, {})


def test_vendor_messages_are_ignored(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, "denstat")
    assert decode_message(Frame(Header(0xE0, 1), b"\xc1")) is None
    assert [r.levelno for r in caplog.records] == [logging.DEBUG]


def test_unknown_message_is_dropped(caplog: pytest.LogCaptureFixture) -> None:
    assert decode_message(Frame(Header(0x7F, 1))) is None
    assert [r.levelno for r in caplog.records] == [logging.WARNING]


def test_message_types() -> None:
    assert not any(t >= 0xE0 for t in MsgType)
    replies = {t.name for t in MsgType if t.is_reply}
    assert replies == {
        "ACK",
        "NACK",
        "INFO",
        "STATUS",
        "READING",
        "IO_STATE",
        "TEMPS",
        "CAL_DATA",
        "LDR_INFO",
    }


def test_point_flags() -> None:
    assert PointFlag(0b101000) == PointFlag.RANGE_CHANGED | PointFlag.EXCLUDED
