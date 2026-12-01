import socket
import struct
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote_to_bytes, urlparse

from torrentguard import bencode, tracker
from torrentguard.tracker import TrackerError, build_query, parse_peers

INFO_HASH = bytes(range(20))
PEER_ID = b"-TG0100-" + b"0123456789ab"


class TestBuildQuery(unittest.TestCase):
    def test_encodes_raw_bytes(self):
        q = build_query(INFO_HASH, PEER_ID, port=0, left=123, event="started")
        self.assertIn("info_hash=%00%01%02", q)
        self.assertIn("peer_id=-TG0100-0123456789ab", q)
        self.assertIn("left=123", q)
        self.assertIn("uploaded=0", q)
        self.assertIn("event=started", q)
        self.assertIn("compact=1", q)

    def test_rejects_bad_sizes(self):
        with self.assertRaises(TrackerError):
            build_query(b"x" * 19, PEER_ID)
        with self.assertRaises(TrackerError):
            build_query(INFO_HASH, b"x" * 21)
        with self.assertRaises(TrackerError):
            build_query(INFO_HASH, PEER_ID, port=70000)
        with self.assertRaises(TrackerError):
            build_query(INFO_HASH, PEER_ID, event="pwn")


class TestParsePeers(unittest.TestCase):
    def test_compact_v4(self):
        blob = bytes([1, 2, 3, 4, 0x1F, 0x90, 9, 9, 9, 9, 0, 80])
        self.assertEqual(parse_peers(blob), [("1.2.3.4", 8080), ("9.9.9.9", 80)])

    def test_compact_v6(self):
        v6 = bytes.fromhex("26064700000000000000000000001111") + bytes([0x1F, 0x90])
        self.assertEqual(parse_peers(v6, ipv6=True), [("2606:4700::1111", 8080)])

    def test_private_and_bogus_dropped(self):
        blob = (bytes([192, 168, 1, 5, 0, 80])      # private
                + bytes([127, 0, 0, 1, 0, 80])      # loopback
                + bytes([100, 64, 0, 1, 0, 80])     # carrier-grade NAT
                + bytes([1, 2, 3, 4, 0, 0])         # port 0
                + bytes([5, 6, 7, 8, 0, 80]))       # good
        self.assertEqual(parse_peers(blob), [("5.6.7.8", 80)])

    def test_dict_form(self):
        peers = [{b"ip": b"8.8.8.8", b"port": 51413},
                 {b"ip": b"bad", b"port": 1},
                 {b"ip": b"8.8.8.8", b"port": 51413}]
        self.assertEqual(parse_peers(peers), [("8.8.8.8", 51413)])

    def test_peer_cap(self):
        blob = b"".join(bytes([8, 8, (i >> 8) & 255, i & 255, 0, 80]) for i in range(5000))
        self.assertEqual(len(parse_peers(blob)), tracker.MAX_PEERS)


def _serve_http(body_fn):
    """Start a one-route HTTP tracker; returns (base_url, calls, shutdown)."""
    calls: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            qs = parse_qs(urlparse(self.path).query, keep_blank_values=True)
            decoded = {k: unquote_to_bytes(v[0]) for k, v in qs.items()}
            calls.append(decoded)
            status, body = body_fn(decoded)
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    return f"http://127.0.0.1:{port}/announce", calls, server


def good_body(_qs):
    compact = bytes([1, 2, 3, 4, 0x1F, 0x90])
    return 200, bencode.encode({b"interval": 900, b"peers": compact,
                                b"complete": 7, b"incomplete": 3})


class TestHttpAnnounce(unittest.IsolatedAsyncioTestCase):
    async def test_success(self):
        url, calls, server = _serve_http(good_body)
        try:
            res = await tracker.announce(url, INFO_HASH, PEER_ID, port=0, left=999,
                                         event="started")
            self.assertTrue(res.ok, res.failure)
            self.assertEqual(res.peers, [("1.2.3.4", 8080)])
            self.assertEqual(res.interval, 900)
            self.assertEqual((res.seeders, res.leechers), (7, 3))
            sent = calls[0]
            self.assertEqual(sent["info_hash"], INFO_HASH)
            self.assertEqual(sent["peer_id"], PEER_ID)
            self.assertEqual(sent["left"], b"999")
            self.assertEqual(sent["uploaded"], b"0")
            self.assertEqual(sent["event"], b"started")
            self.assertEqual(sent["port"], b"0")
        finally:
            server.shutdown()

    async def test_failure_reason(self):
        body = bencode.encode({b"failure reason": b"torrent not registered"})
        url, _, server = _serve_http(lambda qs: (200, body))
        try:
            res = await tracker.announce(url, INFO_HASH, PEER_ID)
            self.assertFalse(res.ok)
            self.assertIn("not registered", res.failure)
        finally:
            server.shutdown()

    async def test_garbage_body(self):
        url, _, server = _serve_http(lambda qs: (200, b"<html>gotcha</html>"))
        try:
            with self.assertRaises(TrackerError):
                await tracker.announce(url, INFO_HASH, PEER_ID)
        finally:
            server.shutdown()

    async def test_oversized_body_rejected(self):
        huge = bencode.encode({b"peers": b"", b"junk": b"x" * (5 * 1024 * 1024)})
        url, _, server = _serve_http(lambda qs: (200, huge))
        try:
            with self.assertRaises(TrackerError):
                await tracker.announce(url, INFO_HASH, PEER_ID)
        finally:
            server.shutdown()

    async def test_unsupported_scheme(self):
        with self.assertRaises(TrackerError):
            await tracker.announce("wss://x/announce", INFO_HASH, PEER_ID)

    async def test_dead_tracker_returns_failure(self):
        res = await tracker.announce_all(
            ["http://127.0.0.1:1/announce"], INFO_HASH, PEER_ID, timeout=2)
        self.assertEqual(len(res), 1)
        self.assertFalse(res[0].ok)


class UdpTracker:
    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self.announces: list[tuple] = []
        self.drop_announces = 0
        self.stop = False
        self.conn_id = 0x1122334455667788
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        while not self.stop:
            try:
                data, addr = self.sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                return
            if len(data) < 16:
                continue
            proto_id, action, txn = struct.unpack(">QII", data[:16])
            if action == 0 and proto_id == tracker.UDP_PROTOCOL_ID:
                self.sock.sendto(struct.pack(">IIQ", 0, txn, self.conn_id), addr)
            elif action == 1 and len(data) >= 98:
                if self.drop_announces > 0:
                    self.drop_announces -= 1
                    continue
                (conn, act, txn2, ih, pid, downloaded, left, uploaded,
                 ev, ip, key, numwant, port) = struct.unpack(">QII20s20sQQQIIIiH", data[:98])
                self.announces.append(dict(conn=conn, ih=ih, pid=pid,
                                           downloaded=downloaded, left=left,
                                           uploaded=uploaded, event=ev,
                                           port=port, numwant=numwant))
                body = struct.pack(">IIII", 1, txn2, 1200, 4) + struct.pack(
                    ">IIII", 2, 0, 0, 0)
                body += bytes([9, 9, 9, 9, 0, 80])
                self.sock.sendto(body, addr)

    def close(self):
        self.stop = True
        self.sock.close()


class TestUdpAnnounce(unittest.IsolatedAsyncioTestCase):
    async def test_success(self):
        srv = UdpTracker()
        try:
            url = f"udp://127.0.0.1:{srv.port}/announce"
            res = await tracker.announce(url, INFO_HASH, PEER_ID, port=0,
                                         left=4096, event="started", timeout=5)
            self.assertTrue(res.ok, res.failure)
            self.assertEqual(res.interval, 1200)
            self.assertEqual(res.peers, [("9.9.9.9", 80)])
            self.assertEqual(len(srv.announces), 1)
            got = srv.announces[0]
            self.assertEqual(got["conn"], srv.conn_id)
            self.assertEqual(got["ih"], INFO_HASH)
            self.assertEqual(got["pid"], PEER_ID)
            self.assertEqual(got["left"], 4096)
            self.assertEqual(got["uploaded"], 0)
            self.assertEqual(got["event"], 2)  # started
            self.assertEqual(got["port"], 0)
        finally:
            srv.close()

    async def test_udp_retries_after_a_lost_packet(self):
        """A single dropped announce datagram must not fail the announce."""
        srv = UdpTracker()
        srv.drop_announces = 1
        try:
            url = f"udp://127.0.0.1:{srv.port}/announce"
            res = await tracker.announce(url, INFO_HASH, PEER_ID, port=6881,
                                         left=4096, event="started", timeout=6)
            self.assertTrue(res.ok, res.failure)
            self.assertEqual(res.peers, [("9.9.9.9", 80)])
        finally:
            srv.close()

    async def test_no_server_times_out(self):
        # A bound-but-silent socket: must time out, not hang.
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        try:
            with self.assertRaises(TrackerError):
                await tracker.announce(f"udp://127.0.0.1:{port}/a", INFO_HASH,
                                       PEER_ID, timeout=2)
        finally:
            sock.close()


if __name__ == "__main__":
    unittest.main()
