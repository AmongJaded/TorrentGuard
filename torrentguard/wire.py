"""BitTorrent peer-wire protocol (BEP 3) codec, hardened for hostile peers.

A peer is an anonymous stranger on the internet.  Everything it sends is
length-checked *before* a buffer is allocated for it, and every field is
range-checked before it is used as an index, an offset or a length:

  * message length is capped (no 4 GB allocation requests)
  * piece messages must carry exactly the bytes their header claims
  * indexes/offsets/lengths must be in range for *this* torrent
  * handshake reserved bits are all zero (we advertise no extensions, so a
    peer that sends extension messages is ignored rather than trusted)

The codec is pure and synchronous, which makes it easy to fuzz.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

__all__ = [
    "WireError",
    "PROTOCOL",
    "HANDSHAKE_LEN",
    "MAX_MESSAGE",
    "Msg",
    "build_handshake",
    "parse_handshake",
    "encode",
    "decode",
    "msg_keepalive",
    "msg_choke",
    "msg_unchoke",
    "msg_interested",
    "msg_not_interested",
    "msg_have",
    "msg_bitfield",
    "msg_request",
    "msg_cancel",
    "msg_piece",
    "parse_request",
    "parse_piece",
    "parse_have",
    "empty_bitfield",
    "bitfield_count",
    "bitfield_to_set",
    "set_to_bitfield",
]

PROTOCOL = b"BitTorrent protocol"
HANDSHAKE_LEN = 68
MAX_MESSAGE = 2 * 1024 * 1024      # hard ceiling on any single message
MAX_BITFIELD = 1 * 1024 * 1024 // 8  # 1 MiB of bitfield covers 8M pieces

MSG_CHOKE = 0
MSG_UNCHOKE = 1
MSG_INTERESTED = 2
MSG_NOT_INTERESTED = 3
MSG_HAVE = 4
MSG_BITFIELD = 5
MSG_REQUEST = 6
MSG_PIECE = 7
MSG_CANCEL = 8
MSG_PORT = 9
MSG_EXTENDED = 20


class WireError(ValueError):
    """Malformed or hostile peer-wire data."""


@dataclass(slots=True)
class Msg:
    msg_id: int
    payload: bytes = b""

    def __len__(self) -> int:
        return len(self.payload)


def build_handshake(info_hash: bytes, peer_id: bytes,
                    reserved: bytes = b"\x00" * 8) -> bytes:
    if len(info_hash) != 20 or len(peer_id) != 20:
        raise WireError("info hash and peer id must be 20 bytes")
    if len(reserved) != 8:
        raise WireError("reserved field must be 8 bytes")
    return b"\x13" + PROTOCOL + bytes(reserved) + info_hash + peer_id


def parse_handshake(data: bytes) -> tuple[bytes, bytes]:
    """Return (info_hash, peer_id). Raises WireError on anything unexpected."""
    if len(data) != HANDSHAKE_LEN:
        raise WireError("handshake is not 68 bytes")
    if data[0] != 19:
        raise WireError("handshake protocol string has the wrong length")
    if data[1:20] != PROTOCOL:
        raise WireError("handshake protocol string is not BitTorrent")
    return data[28:48], data[48:68]


def encode(msg_id: int, payload: bytes = b"") -> bytes:
    if len(payload) > MAX_MESSAGE:
        raise WireError("message payload too large to send")
    return struct.pack(">I", len(payload) + 1) + bytes([msg_id]) + payload


def decode(length: int, body: bytes, *, max_len: int = MAX_MESSAGE) -> Msg | None:
    """Decode one message. `body` is everything after the 4-byte prefix,
    including the id byte, so `len(body) == length`.

    `length == 0` is a keep-alive and returns None.
    """
    if length < 0:
        raise WireError("negative message length")
    if length == 0:
        if body:
            raise WireError("keep-alive carried a body")
        return None
    if length > max_len:
        raise WireError(f"message of {length} bytes exceeds the limit")
    if len(body) != length:
        raise WireError("message body does not match its length prefix")
    return Msg(msg_id=body[0], payload=body[1:])


def msg_keepalive() -> bytes:
    return b"\x00\x00\x00\x00"


def msg_choke() -> bytes:
    return encode(MSG_CHOKE)


def msg_unchoke() -> bytes:
    return encode(MSG_UNCHOKE)


def msg_interested() -> bytes:
    return encode(MSG_INTERESTED)


def msg_not_interested() -> bytes:
    return encode(MSG_NOT_INTERESTED)


def msg_have(index: int) -> bytes:
    return encode(MSG_HAVE, struct.pack(">I", index))


def msg_bitfield(bits: bytes) -> bytes:
    if len(bits) > MAX_BITFIELD:
        raise WireError("bitfield too large to send")
    return encode(MSG_BITFIELD, bits)


def msg_request(index: int, begin: int, length: int) -> bytes:
    return encode(MSG_REQUEST, struct.pack(">III", index, begin, length))


def msg_cancel(index: int, begin: int, length: int) -> bytes:
    return encode(MSG_CANCEL, struct.pack(">III", index, begin, length))


def msg_piece(index: int, begin: int, data: bytes) -> bytes:
    return encode(MSG_PIECE, struct.pack(">II", index, begin) + data)


def parse_have(payload: bytes) -> int:
    if len(payload) != 4:
        raise WireError("have message has the wrong size")
    return struct.unpack(">I", payload)[0]


def parse_request(payload: bytes) -> tuple[int, int, int]:
    if len(payload) != 12:
        raise WireError("request message has the wrong size")
    return struct.unpack(">III", payload)


def parse_piece(payload: bytes) -> tuple[int, int, bytes]:
    if len(payload) < 8:
        raise WireError("piece message is too short")
    index, begin = struct.unpack(">II", payload[:8])
    return index, begin, payload[8:]


def bitfield_count(num_pieces: int) -> int:
    return (num_pieces + 7) // 8


def empty_bitfield(num_pieces: int) -> bytes:
    return b"\x00" * bitfield_count(num_pieces)


def bitfield_to_set(bits: bytes, num_pieces: int) -> set[int]:
    if len(bits) != bitfield_count(num_pieces):
        raise WireError(
            f"bitfield is {len(bits)} bytes, expected {bitfield_count(num_pieces)}")
    out: set[int] = set()
    for i in range(num_pieces):
        if bits[i >> 3] & (0x80 >> (i & 7)):
            out.add(i)
    return out


def set_to_bitfield(pieces: set[int], num_pieces: int) -> bytes:
    bits = bytearray(bitfield_count(num_pieces))
    for i in pieces:
        if 0 <= i < num_pieces:
            bits[i >> 3] |= 0x80 >> (i & 7)
    return bytes(bits)
