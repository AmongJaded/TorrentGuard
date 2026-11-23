"""Standalone seeder for integration tests.

Usage: python3 tests/seeder_main.py <file.torrent> <payload.bin>
Prints "PORT <n>" then serves pieces forever on 127.0.0.1.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from torrentguard import metainfo          # noqa: E402
from helpers import BasePeer               # noqa: E402


async def main(torrent_path: str, payload_path: str) -> None:
    meta = metainfo.read_torrent_file(torrent_path)
    with open(payload_path, "rb") as fh:
        payload = fh.read()
    peer = BasePeer(meta, payload)
    await peer.start()
    print(f"PORT {peer.port}", flush=True)
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2]))
