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
from helpers import BasePeer, ExtPeer      # noqa: E402


async def main(torrent_path: str, payload_path: str, delay: float = 0.0) -> None:
    meta = metainfo.read_torrent_file(torrent_path)
    with open(payload_path, "rb") as fh:
        payload = fh.read()
    peer = (ExtPeer(meta, payload, open(torrent_path, "rb").read(),
                    block_delay=delay)
            if os.environ.get("TG_SEEDER_EXT") == "1"
            else BasePeer(meta, payload, block_delay=delay))
    await peer.start()
    print(f"PORT {peer.port}", flush=True)
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2],
                     float(sys.argv[3]) if len(sys.argv) > 3 else 0.0))
