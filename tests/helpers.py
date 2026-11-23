"""Test doubles for the wire protocol: honest seeders and hostile peers."""

from __future__ import annotations

import asyncio
import os
import struct

from torrentguard import wire
from torrentguard.metainfo import MetaInfo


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
                self.meta.info_hash, self.my_peer_id))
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
