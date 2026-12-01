"""Strict bencode codec.

Torrent metadata is attacker-controlled data: anyone can hand you a .torrent
file or push bytes at you through the peer protocol.  This decoder therefore
enforces hard limits instead of trusting the input:

  * maximum nesting depth (blocks stack-exhaustion payloads)
  * maximum number of keys / list items
  * maximum size of a single byte string
  * integers must be `i<digits>e`, bounded to 64 bits
  * trailing garbage after the top-level value is an error
  * duplicate dictionary keys are rejected (they enable parser-differential
    attacks: two tools see two different infohashes for the same file)

Encoding is canonical: dictionary keys are sorted byte-wise.
"""

from __future__ import annotations

import hashlib
from typing import Any

__all__ = [
    "BencodeError",
    "decode",
    "decode_prefix",
    "decode_with_spans",
    "encode",
    "encode_dict",
    "sha1_info_hash",
]

MAX_DEPTH = 32
MAX_ITEMS = 200_000
MAX_NODES = 2_000_000
MAX_BYTES = 64 * 1024 * 1024  # a single string may not exceed this
MAX_INT = 2**63 - 1


class BencodeError(ValueError):
    """Raised when bencoded input is malformed or exceeds safety limits."""


def _fail(msg: str, pos: int | None = None) -> BencodeError:
    if pos is None:
        return BencodeError(msg)
    return BencodeError(f"{msg} (at byte {pos})")


class _Decoder:
    __slots__ = ("data", "pos", "n", "max_bytes", "spans", "nodes")

    def __init__(self, data: bytes, max_bytes: int) -> None:
        self.data = data
        self.pos = 0
        self.n = len(data)
        self.max_bytes = max_bytes
        self.nodes = 0
        # Byte ranges of top-level dictionary values, used to hash the exact
        # `info` bytes of a .torrent instead of a re-encoded copy.
        self.spans: dict[bytes, tuple[int, int]] = {}

    def _need(self, count: int) -> None:
        if self.pos + count > self.n:
            raise _fail("unexpected end of input", self.pos)

    def _read_until(self, terminator: int) -> bytes:
        idx = self.data.find(bytes((terminator,)), self.pos)
        if idx < 0:
            raise _fail(f"missing terminator {terminator!r}", self.pos)
        chunk = self.data[self.pos:idx]
        self.pos = idx + 1
        return chunk

    def value(self, depth: int) -> Any:
        if depth > MAX_DEPTH:
            raise _fail(f"nesting deeper than {MAX_DEPTH} levels", self.pos)
        self.nodes += 1
        if self.nodes > MAX_NODES:
            raise _fail(f"more than {MAX_NODES} values", self.pos)
        self._need(1)
        c = self.data[self.pos]
        if c == 0x69:  # 'i'
            self.pos += 1
            raw = self._read_until(0x65)  # 'e'
            if not raw or raw in (b"-", b"+"):
                raise _fail("empty integer", self.pos)
            try:
                num = int(raw)
            except ValueError:
                raise _fail(f"bad integer {raw!r}", self.pos) from None
            if num > MAX_INT or num < -MAX_INT:
                raise _fail("integer out of 64-bit range", self.pos)
            return num
        if c == 0x6C:  # 'l'
            self.pos += 1
            out: list[Any] = []
            while True:
                self._need(1)
                if self.data[self.pos] == 0x65:  # 'e'
                    self.pos += 1
                    return out
                if len(out) >= MAX_ITEMS:
                    raise _fail(f"list longer than {MAX_ITEMS} items", self.pos)
                out.append(self.value(depth + 1))
        if c == 0x64:  # 'd'
            self.pos += 1
            out: dict[bytes, Any] = {}
            while True:
                self._need(1)
                if self.data[self.pos] == 0x65:  # 'e'
                    self.pos += 1
                    return out
                if len(out) >= MAX_ITEMS:
                    raise _fail(f"dict longer than {MAX_ITEMS} keys", self.pos)
                if not 0x30 <= self.data[self.pos] <= 0x39:  # key must be bytes
                    raise _fail("dictionary key must be a byte string", self.pos)
                key = self.value(depth + 1)
                if not isinstance(key, bytes):
                    raise _fail("dictionary key must be a byte string", self.pos)
                if key in out:
                    raise _fail(f"duplicate dictionary key {key!r}", self.pos)
                value_start = self.pos
                out[key] = self.value(depth + 1)
                if depth == 0:
                    # Keep the raw value bytes for top-level keys only.  The
                    # BitTorrent info hash is the SHA-1 of the exact bencoded
                    # `info` value, not of a canonical re-encoding.
                    self.spans[key] = (value_start, self.pos)
        if 0x30 <= c <= 0x39:  # '0'..'9'
            start = self.pos
            colon = self.data.find(b":", start)
            if colon < 0:
                raise _fail("byte string length not followed by ':'", start)
            raw_len = self.data[start:colon]
            if not raw_len.isdigit():
                raise _fail(f"bad byte string length {raw_len!r}", start)
            if len(raw_len) > 10:
                raise _fail("byte string length absurdly long", start)
            length = int(raw_len)
            if length > self.max_bytes:
                raise _fail(f"byte string of {length} bytes exceeds limit", start)
            end = colon + 1 + length
            if end > self.n:
                raise _fail(f"byte string runs past end ({length} bytes)", start)
            self.pos = end
            return self.data[colon + 1:end]
        raise _fail(f"unexpected byte 0x{c:02x}", self.pos)


def decode(data: bytes | bytearray | memoryview, *, max_bytes: int = MAX_BYTES) -> Any:
    """Decode exactly one bencoded value; trailing bytes are an error."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise BencodeError("decode() expects bytes")
    raw = bytes(data)
    dec = _Decoder(raw, max_bytes)
    value = dec.value(0)
    if dec.pos != dec.n:
        raise _fail("trailing data after top-level value", dec.pos)
    return value


def decode_prefix(data: bytes | bytearray | memoryview, *,
                  max_bytes: int = MAX_BYTES) -> tuple[Any, int]:
    """Decode one value, returning it plus the number of bytes consumed.

    Used for stream parsing (e.g. reading one message off a socket buffer).
    """
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise BencodeError("decode_prefix() expects bytes")
    raw = bytes(data)
    dec = _Decoder(raw, max_bytes)
    value = dec.value(0)
    return value, dec.pos


def decode_with_spans(
    data: bytes | bytearray | memoryview, *, max_bytes: int = MAX_BYTES
) -> tuple[Any, dict[bytes, tuple[int, int]]]:
    """Decode exactly one value, plus raw byte ranges of top-level dict values.

    A top-level dictionary's values are recorded as ``(start, end)`` offsets
    into the input.  Torrent parsing uses this for ``info``: its SHA-1 must be
    computed from the bytes as they appeared in the file, because BitTorrent
    does not require dictionary keys to be sorted.  Re-encoding first would
    silently compute a different info hash for a non-canonical torrent.
    """
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise BencodeError("decode_with_spans() expects bytes")
    raw = bytes(data)
    dec = _Decoder(raw, max_bytes)
    value = dec.value(0)
    if dec.pos != dec.n:
        raise _fail("trailing data after top-level value", dec.pos)
    return value, dec.spans


def encode(obj: Any) -> bytes:
    """Canonically encode ints, bytes, str, lists/tuples and dicts."""
    out: list[bytes] = []
    _encode(obj, out)
    return b"".join(out)


def _encode(obj: Any, out: list[bytes]) -> None:
    if isinstance(obj, bool):
        raise BencodeError("bencode has no boolean type")
    if isinstance(obj, int):
        out.append(b"i" + str(obj).encode("ascii") + b"e")
    elif isinstance(obj, (bytes, bytearray, memoryview)):
        b = bytes(obj)
        out.append(str(len(b)).encode("ascii") + b":" + b)
    elif isinstance(obj, str):
        b = obj.encode("utf-8")
        out.append(str(len(b)).encode("ascii") + b":" + b)
    elif isinstance(obj, (list, tuple)):
        out.append(b"l")
        for item in obj:
            _encode(item, out)
        out.append(b"e")
    elif isinstance(obj, dict):
        items: list[tuple[bytes, Any]] = []
        for key, val in obj.items():
            if isinstance(key, str):
                kb = key.encode("utf-8")
            elif isinstance(key, (bytes, bytearray)):
                kb = bytes(key)
            else:
                raise BencodeError("dictionary keys must be str or bytes")
            items.append((kb, val))
        items.sort(key=lambda kv: kv[0])
        out.append(b"d")
        for kb, val in items:
            out.append(str(len(kb)).encode("ascii") + b":" + kb)
            _encode(val, out)
        out.append(b"e")
    else:
        raise BencodeError(f"cannot bencode {type(obj).__name__}")


def encode_dict(items: dict[Any, Any]) -> bytes:
    return encode(items)


def sha1_info_hash(info: dict[Any, Any]) -> bytes:
    """20-byte SHA-1 of the canonical `info` dictionary."""
    return hashlib.sha1(encode(info)).digest()
