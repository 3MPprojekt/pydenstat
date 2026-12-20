"""Framing tests. Expected bytes are written out by hand, not produced by the codec."""

import logging
import random

import pytest

from denstat.errors import ProtocolError
from denstat.framing import (
    MAX_FRAME_SIZE,
    MAX_PAYLOAD_SIZE,
    Frame,
    FrameDecoder,
    Header,
    cobs_decode,
    cobs_encode,
    crc16,
    decode_frame,
    encode_frame,
    pack_header,
    unpack_header,
)

RUN_254 = bytes(range(1, 255))

COBS_VECTORS = [
    (b"", "01"),
    (b"\x00", "01 01"),
    (b"\x00\x00", "01 01 01"),
    (b"\x00\x11\x00", "01 02 11 01"),
    (b"\x11\x22\x00\x33", "03 11 22 02 33"),
    (b"\x11\x22\x33\x44", "05 11 22 33 44"),
    (b"\x11\x00\x00\x00", "02 11 01 01 01"),
    (RUN_254[:253], "fe" + RUN_254[:253].hex()),
    (RUN_254, "ff" + RUN_254.hex()),
    (b"\x00" + RUN_254, "01 ff" + RUN_254.hex()),
    (RUN_254 + b"\xff", "ff" + RUN_254.hex() + "02 ff"),
    (RUN_254 + b"\x00", "ff" + RUN_254.hex() + "01 01"),
    (RUN_254 + RUN_254, ("ff" + RUN_254.hex()) * 2),
]

PING_FRAME = bytes.fromhex("04 01 03 01 01 03 b1 17 00")
CELL_FRAME = bytes.fromhex("05 01 10 34 12 08 81 a2 6f 6e c3 64 3a 00")
CELL_PAYLOAD = bytes.fromhex("81 a2 6f 6e c3")


def raw_frame(header: Header, payload: bytes = b"") -> bytes:
    """Build a frame without the encoder's checks."""
    body = pack_header(header) + payload
    return cobs_encode(body + crc16(body).to_bytes(2, "little")) + b"\x00"


@pytest.mark.parametrize(("data", "encoded"), COBS_VECTORS)
def test_cobs_vectors(data: bytes, encoded: str) -> None:
    assert cobs_encode(data) == bytes.fromhex(encoded)
    assert cobs_decode(bytes.fromhex(encoded)) == data


def test_cobs_accepts_trailing_code_after_full_run() -> None:
    assert cobs_decode(b"\xff" + RUN_254 + b"\x01") == RUN_254


def test_cobs_random_round_trip() -> None:
    rng = random.Random(0)
    for _ in range(500):
        data = bytes(rng.choices(range(256), weights=[rng.random() * 50] + [1] * 255, k=700))
        data = data[: rng.randrange(701)]
        encoded = cobs_encode(data)
        assert 0 not in encoded
        assert cobs_decode(encoded) == data


@pytest.mark.parametrize("data", [b"", b"\x03\x11", b"\x02\x00", b"\x00"])
def test_cobs_decode_invalid(data: bytes) -> None:
    with pytest.raises(ProtocolError):
        cobs_decode(data)


@pytest.mark.parametrize(
    ("data", "expected"),
    [(b"123456789", 0x29B1), (b"", 0xFFFF), (b"A", 0xB915), (b"\x00", 0xE1F0)],
)
def test_crc16_vectors(data: bytes, expected: int) -> None:
    assert crc16(data) == expected


def test_header_vector() -> None:
    header = Header(type=0x90, seq=0x1234, flags=0x01)
    assert pack_header(header) == bytes.fromhex("01 90 34 12 01")
    assert unpack_header(bytes.fromhex("01 90 34 12 01")) == header


@pytest.mark.parametrize("header", [Header(0x03, 65536), Header(0x03, -1), Header(256, 0)])
def test_header_out_of_range(header: Header) -> None:
    with pytest.raises(ProtocolError):
        pack_header(header)


def test_header_too_short() -> None:
    with pytest.raises(ProtocolError):
        unpack_header(b"\x01\x02\x03\x04")


def test_frame_vectors() -> None:
    assert encode_frame(0x03, 1) == PING_FRAME
    assert encode_frame(0x10, 0x1234, CELL_PAYLOAD) == CELL_FRAME
    assert decode_frame(PING_FRAME[:-1]) == Frame(Header(0x03, 1))
    assert decode_frame(CELL_FRAME[:-1]) == Frame(Header(0x10, 0x1234), CELL_PAYLOAD)


@pytest.mark.parametrize("msg_type", [0xE0, 0xEF, 0xFF])
def test_vendor_types_are_never_encoded(msg_type: int) -> None:
    with pytest.raises(ProtocolError, match="reserved"):
        encode_frame(msg_type, 1)


@pytest.mark.parametrize("fill", [b"\x00", b"\x55"])
def test_payload_size_limit(fill: bytes) -> None:
    assert MAX_PAYLOAD_SIZE == 4089
    payload = fill * MAX_PAYLOAD_SIZE
    (frame,) = FrameDecoder().feed(encode_frame(0x20, 7, payload))
    assert frame.payload == payload
    with pytest.raises(ProtocolError, match="exceeds"):
        encode_frame(0x20, 7, payload + b"\x00")


def test_decode_frame_rejects_wrong_sizes() -> None:
    with pytest.raises(ProtocolError, match="too short"):
        decode_frame(cobs_encode(b"\x01\x03\x01\x00\x00\xff"))
    with pytest.raises(ProtocolError, match="too long"):
        decode_frame(cobs_encode(bytes(MAX_FRAME_SIZE + 1)))


def test_decoder_handles_any_split() -> None:
    stream = b"\x00\x00" + PING_FRAME + b"\x00" + CELL_FRAME
    for size in range(1, len(stream) + 1):
        decoder = FrameDecoder()
        frames = []
        for i in range(0, len(stream), size):
            frames += decoder.feed(stream[i : i + size])
        assert [f.header.type for f in frames] == [0x03, 0x10]


def test_empty_frames_are_silent(caplog: pytest.LogCaptureFixture) -> None:
    assert FrameDecoder().feed(b"\x00\x00\x00") == []
    assert not caplog.records


@pytest.mark.parametrize("index", range(len(PING_FRAME) - 1))
def test_decoder_recovers_from_corruption(index: int, caplog: pytest.LogCaptureFixture) -> None:
    bad = bytearray(PING_FRAME)
    bad[index] ^= 0x40
    frames = FrameDecoder().feed(bytes(bad) + CELL_FRAME)
    assert [f.header.type for f in frames] == [0x10]
    assert [r.levelno for r in caplog.records] == [logging.WARNING]


def test_decoder_drops_foreign_version(caplog: pytest.LogCaptureFixture) -> None:
    decoder = FrameDecoder()
    frames = decoder.feed(raw_frame(Header(0x83, 1, ver=2)) + PING_FRAME)
    assert [f.header.type for f in frames] == [0x03]
    assert decoder.foreign_version == 2
    assert "version 2" in caplog.text


def test_decoder_flags(caplog: pytest.LogCaptureFixture) -> None:
    decoder = FrameDecoder()
    assert decoder.feed(raw_frame(Header(0x90, 1, flags=0x01))) == []
    assert "fragmentation" in caplog.text
    assert len(decoder.feed(raw_frame(Header(0x90, 1, flags=0x02)))) == 1


def test_decoder_bounds_memory_and_recovers(caplog: pytest.LogCaptureFixture) -> None:
    decoder = FrameDecoder()
    for _ in range(100):
        assert decoder.feed(b"\x55" * 1000) == []
        assert len(decoder._buffer) < 2 * MAX_FRAME_SIZE
    assert [f.header.type for f in decoder.feed(b"\x00" + PING_FRAME)] == [0x03]
    assert caplog.text.count("too long") == 1
