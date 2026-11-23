"""Test doubles for the wire protocol: honest seeders and hostile peers."""

from __future__ import annotations

import asyncio
import hashlib
import os
import struct

from torrentguard import bencode, wire
from torrentguard.metainfo import MetaInfo

EXT_RESERVED = b"\x00\x00\x00\x00\x00\x10\x00\x00"
EXT_MSG = 20


class BasePeer:
    def __init__(self, meta: MetaInfo, payload: bytes,
                 block_delay: float = 0.0) -> None:
        self.meta = meta
        self.payload = payload
        self.block_delay = block_delay
        self.server: asyncio.AbstractServer | None = None
        self.port = 0
        self.received_ids: list[int] = []
        self.piece_messages_from_client = 0
        self.have_messages_from_client = 0
        self.unchoke_sent_to_client = 0
        self.client_bitfield: bytes | None = None
        self.client_peer_id: bytes = b""
        self.served_blocks = 0
        self.requests_from_client = 0
        self.connections = 0
        self._conns: list[asyncio.StreamWriter] = []
        self._tasks: list[asyncio.Task] = []
        self.my_peer_id = (b"-SD0001-" + os.urandom(6).hex().encode())[:20]
        self.reserved = b"\x00" * 8

    async def start(self) -> None:
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self.server:
            self.server.close()
            try:
                await self.server.wait_closed()
            except Exception:
                pass
        for writer in self._conns:
            try:
                writer.close()
            except Exception:
                pass
        for task in self._tasks:
            task.cancel()

    async def _handle(self, reader: asyncio.StreamReader,
                      writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        self._conns.append(writer)
        try:
            raw = await reader.readexactly(68)
            info_hash, peer_id = wire.parse_handshake(raw)
            self.client_peer_id = peer_id
            if info_hash != self.meta.info_hash:
                writer.close()
                return
            writer.write(wire.build_handshake(
                self.meta.info_hash, self.my_peer_id, reserved=self.reserved))
            await self.on_connected(writer)
            await writer.drain()
            await self._serve(reader, writer)
        except (asyncio.IncompleteReadError, ConnectionError, asyncio.CancelledError):
            pass
        finally:
            try:
                writer.close()
            except Exception:
                pass

    async def on_connected(self, writer: asyncio.StreamWriter) -> None:
        bits = b"\xff" * wire.bitfield_count(self.meta.piece_count)
        writer.write(wire.msg_bitfield(bits))
        writer.write(wire.msg_unchoke())
        self.unchoke_sent_to_client += 1

    def block_data(self, index: int, begin: int, length: int) -> bytes:
        start = index * self.meta.piece_length + begin
        return self.payload[start:start + length]

    async def _serve(self, reader: asyncio.StreamReader,
                     writer: asyncio.StreamWriter) -> None:
        while True:
            length_raw = await reader.readexactly(4)
            (length,) = struct.unpack(">I", length_raw)
            if length == 0:
                continue
            body = await reader.readexactly(length)
            msg = wire.decode(length, body)
            if msg is None:
                continue
            self.received_ids.append(msg.msg_id)
            if msg.msg_id == wire.MSG_PIECE:
                self.piece_messages_from_client += 1
            elif msg.msg_id == wire.MSG_HAVE:
                self.have_messages_from_client += 1
            elif msg.msg_id == wire.MSG_BITFIELD:
                self.client_bitfield = msg.payload
            elif msg.msg_id == wire.MSG_REQUEST:
                self.requests_from_client += 1
                index, begin, ln = wire.parse_request(msg.payload)
                if index >= self.meta.piece_count:
                    continue
                data = self.block_data(index, begin, ln)
                writer.write(wire.msg_piece(index, begin, data))
                self.served_blocks += 1
                await writer.drain()
                if self.block_delay:
                    await asyncio.sleep(self.block_delay)

    # -- convenience -----------------------------------------------------
    @property
    def client_sent_any_data(self) -> bool:
        return self.piece_messages_from_client > 0


class CorruptPeer(BasePeer):
    """Sends a corrupted first block, then behaves normally."""

    def __init__(self, meta: MetaInfo, payload: bytes, corrupt_piece: int = 0) -> None:
        super().__init__(meta, payload)
        self.corrupt_piece = corrupt_piece

    def block_data(self, index: int, begin: int, length: int) -> bytes:
        data = bytearray(super().block_data(index, begin, length))
        if index == self.corrupt_piece and data:
            for i in range(min(16, len(data))):
                data[i] ^= 0xFF
        return bytes(data)


class UnsolicitedPeer(BasePeer):
    """Answers nothing, then shoves an unrequested piece message at the client."""

    async def on_connected(self, writer: asyncio.StreamWriter) -> None:
        writer.write(wire.msg_bitfield(b"\xff" * wire.bitfield_count(
            self.meta.piece_count)))
        writer.write(wire.msg_unchoke())
        await asyncio.sleep(0.2)
        writer.write(wire.msg_piece(0, 0, b"\x00" * 1024))
        await writer.drain()


class FlakyPeer(BasePeer):
    """Serves exactly one block, then drops the connection (peer dies mid-piece)."""

    def __init__(self, meta: MetaInfo, payload: bytes) -> None:
        super().__init__(meta, payload)
        self.served = 0

    async def _serve(self, reader: asyncio.StreamReader,
                     writer: asyncio.StreamWriter) -> None:
        while True:
            length_raw = await reader.readexactly(4)
            (length,) = struct.unpack(">I", length_raw)
            if length == 0:
                continue
            body = await reader.readexactly(length)
            msg = wire.decode(length, body)
            if msg is None:
                continue
            self.received_ids.append(msg.msg_id)
            if msg.msg_id != wire.MSG_REQUEST:
                continue
            index, begin, ln = wire.parse_request(msg.payload)
            writer.write(wire.msg_piece(index, begin, self.block_data(index, begin, ln)))
            await writer.drain()
            self.served += 1
            break
        writer.close()          # abrupt disconnect: the client keeps a partial piece


class ChokingPeer(BasePeer):
    """Never unchokes: the client must sit idle rather than misbehave."""

    async def on_connected(self, writer: asyncio.StreamWriter) -> None:
        writer.write(wire.msg_bitfield(b"\xff" * wire.bitfield_count(
            self.meta.piece_count)))
        writer.write(wire.msg_choke())


class ExtPeer(BasePeer):
    """Seeder that also serves torrent metadata over BEP 9 (ut_metadata)."""

    UT_METADATA_ID = 3

    def __init__(self, meta: MetaInfo, payload: bytes, torrent_bytes: bytes,
                 *, corrupt_metadata: bool = False, reject: bool = False,
                 total_size_override: int | None = None,
                 block_delay: float = 0.0) -> None:
        super().__init__(meta, payload, block_delay=block_delay)
        raw_info = bencode.decode(torrent_bytes)[b"info"]
        self.info_bytes = bencode.encode(raw_info)
        if hashlib.sha1(self.info_bytes).digest() != meta.info_hash:
            raise ValueError("fixture torrent is not canonically encoded")
        self.reserved = EXT_RESERVED
        self.client_ut_metadata = 1      # learnt from the client's handshake
        self.corrupt_metadata = corrupt_metadata
        self.reject = reject
        self.total_size_override = total_size_override
        self.metadata_requests = 0

    async def on_connected(self, writer: asyncio.StreamWriter) -> None:
        bits = b"\xff" * wire.bitfield_count(self.meta.piece_count)
        writer.write(wire.msg_bitfield(bits))
        writer.write(wire.msg_unchoke())
        writer.write(wire.encode(EXT_MSG, b"\x00" + bencode.encode({
            b"m": {b"ut_metadata": self.UT_METADATA_ID},
            b"v": b"test-seeder/1.0",
            b"reqq": 32,
        })))
        await writer.drain()

    async def _serve(self, reader: asyncio.StreamReader,
                     writer: asyncio.StreamWriter) -> None:
        while True:
            length_raw = await reader.readexactly(4)
            (length,) = struct.unpack(">I", length_raw)
            if length == 0:
                continue
            body = await reader.readexactly(length)
            msg = wire.decode(length, body)
            if msg is None:
                continue
            self.received_ids.append(msg.msg_id)
            if msg.msg_id == EXT_MSG and msg.payload:
                ext_id = msg.payload[0]
                if ext_id == 0:
                    # client's extension handshake: learn which id IT expects
                    head, _used = bencode.decode_prefix(msg.payload[1:])
                    mapping = head.get(b"m") if isinstance(head, dict) else None
                    if isinstance(mapping, dict):
                        got = mapping.get(b"ut_metadata")
                        if isinstance(got, int):
                            self.client_ut_metadata = got
                    continue
                if ext_id == self.UT_METADATA_ID:
                    header, _used = bencode.decode_prefix(msg.payload[1:])
                    if header.get(b"msg_type") != 0:
                        continue
                    self.metadata_requests += 1
                    piece = int(header.get(b"piece", 0))
                    if self.reject:
                        reply = bencode.encode({b"msg_type": 2, b"piece": piece})
                        writer.write(wire.encode(
                            EXT_MSG, bytes([self.client_ut_metadata]) + reply))
                        await writer.drain()
                        continue
                    data = self.info_bytes
                    if self.corrupt_metadata:
                        data = b"x" + data[1:]
                    total = self.total_size_override or len(self.info_bytes)
                    start = piece * 16384
                    chunk = data[start:start + 16384]
                    reply = bencode.encode({b"msg_type": 1, b"piece": piece,
                                            b"total_size": total}) + chunk
                    writer.write(wire.encode(
                        EXT_MSG, bytes([self.client_ut_metadata]) + reply))
                    await writer.drain()
            elif msg.msg_id == wire.MSG_PIECE:
                self.piece_messages_from_client += 1
            elif msg.msg_id == wire.MSG_HAVE:
                self.have_messages_from_client += 1
            elif msg.msg_id == wire.MSG_BITFIELD:
                self.client_bitfield = msg.payload
            elif msg.msg_id == wire.MSG_REQUEST:
                self.requests_from_client += 1
                index, begin, ln = wire.parse_request(msg.payload)
                if index >= self.meta.piece_count:
                    continue
                writer.write(wire.msg_piece(index, begin,
                                            self.block_data(index, begin, ln)))
                self.served_blocks += 1
                await writer.drain()
                if self.block_delay:
                    await asyncio.sleep(self.block_delay)
