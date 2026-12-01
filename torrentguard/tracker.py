"""Tracker announces (HTTP/HTTPS per BEP 3, UDP per BEP 15).

Tracker responses are attacker-controlled and are often the first thing a
malicious torrent touches, so every response is treated as untrusted:

  * strictly bencoded, size-capped, parsed with the hardened decoder
  * peer lists capped in count; every port validated; non-routable peers dropped
  * UDP transaction ids and connection ids verified
  * no proxy/DHT leaking of the peer id: the query carries only what the
    protocol requires (info hash, peer id, zeros for uploaded, bytes left)

Announce is outbound-only.  Nothing here opens a listening socket.
"""

from __future__ import annotations

import asyncio
import ipaddress
import os
import ssl
import socket
import struct
import time
from dataclasses import dataclass, field
from urllib.parse import quote_from_bytes, urlparse

from . import bencode

DEFAULT_ANNOUNCE_PORT = 6881
# Some trackers silently ignore announces that ask for a large peer list
# (observed: opentracker drops numwant=100/200 but answers 50/80 instantly),
# so a modest default and a lower-value retry keep announces working.
DEFAULT_NUMWANT = 50

__all__ = [
    "TrackerError",
    "DEFAULT_ANNOUNCE_PORT",
    "DEFAULT_NUMWANT",
    "AnnounceResult",
    "announce",
    "build_query",
    "parse_peers",
    "UDP_EVENT",
]

MAX_RESPONSE = 4 * 1024 * 1024
MAX_PEERS = 2000
UDP_PROTOCOL_ID = 0x41727101980
UDP_ACTION_CONNECT = 0
UDP_ACTION_ANNOUNCE = 1
UDP_ACTION_ERROR = 3
UDP_EVENT = {"": 0, "completed": 1, "started": 2, "stopped": 3}

Peer = tuple[str, int]


class TrackerError(RuntimeError):
    pass


@dataclass(slots=True)
class AnnounceResult:
    url: str
    peers: list[Peer] = field(default_factory=list)
    interval: int = 1800
    min_interval: int = 0
    seeders: int = 0
    leechers: int = 0
    warning: str = ""
    failure: str = ""
    elapsed: float = 0.0

    @property
    def ok(self) -> bool:
        return not self.failure


def _is_public(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    # `is_global` is stricter than "not private": it also excludes CGNAT,
    # documentation ranges, link-local and other non-routable space.
    return addr.is_global and not addr.is_multicast


def parse_peers(peers_blob: bytes | list, *, allow_private: bool = False,
                ipv6: bool = False) -> list[Peer]:
    """Decode compact (6 bytes/peer v4, 18 bytes/peer v6) or dict peer lists."""
    out: list[Peer] = []
    seen: set[Peer] = set()

    def add(ip: object, port: object) -> None:
        if not isinstance(ip, str) or not isinstance(port, int):
            return
        if not 0 < port < 65536:
            return
        ip = ip.strip()
        if not ip or len(ip) > 45:
            return
        if not _is_public(ip) and not allow_private:
            return
        peer = (ip, port)
        if peer not in seen:
            seen.add(peer)
            out.append(peer)

    if isinstance(peers_blob, bytes):
        step, addr_len = (18, 16) if ipv6 else (6, 4)
        for i in range(0, len(peers_blob) - step + 1, step):
            if ipv6:
                ip = socket.inet_ntop(socket.AF_INET6, peers_blob[i:i + 16])
            else:
                ip = socket.inet_ntoa(peers_blob[i:i + 4])
            (port,) = struct.unpack(">H", peers_blob[i + addr_len:i + addr_len + 2])
            add(ip, port)
    elif isinstance(peers_blob, list):
        for item in peers_blob[:MAX_PEERS]:
            if isinstance(item, dict):
                ip_raw = item.get(b"ip")
                port_raw = item.get(b"port")
                if isinstance(ip_raw, bytes):
                    add(ip_raw.decode("latin-1"), port_raw)
    return out[:MAX_PEERS]


def build_query(info_hash: bytes, peer_id: bytes, *, port: int = 0,
                uploaded: int = 0, downloaded: int = 0, left: int = 0,
                event: str = "", numwant: int = DEFAULT_NUMWANT) -> str:
    """Percent-encoded announce query string (no leading '?')."""
    if len(info_hash) != 20:
        raise TrackerError("info hash must be 20 bytes")
    if len(peer_id) != 20:
        raise TrackerError("peer id must be 20 bytes")
    if not 0 <= port <= 65535:
        raise TrackerError("port out of range")
    if event and event not in UDP_EVENT:
        raise TrackerError(f"unknown announce event {event!r}")
    parts = [
        "info_hash=" + quote_from_bytes(info_hash, safe=""),
        "peer_id=" + quote_from_bytes(peer_id, safe=""),
        f"port={port}", f"uploaded={max(0, uploaded)}",
        f"downloaded={max(0, downloaded)}", f"left={max(0, left)}",
        "compact=1", f"numwant={max(0, min(numwant, MAX_PEERS))}",
    ]
    if event:
        parts.append("event=" + event)
    return "&".join(parts)


def _parse_http_body(body: bytes, url: str, started: float) -> AnnounceResult:
    result = AnnounceResult(url=url, elapsed=time.monotonic() - started)
    try:
        data = bencode.decode(body, max_bytes=MAX_RESPONSE)
    except bencode.BencodeError as exc:
        raise TrackerError(f"tracker sent invalid bencode: {exc}") from None
    if not isinstance(data, dict):
        raise TrackerError("tracker response is not a dictionary")
    failure = data.get(b"failure reason")
    if isinstance(failure, bytes):
        result.failure = failure.decode("utf-8", "replace")[:300]
        return result
    result.warning = (data.get(b"warning message") or b"").decode(
        "utf-8", "replace")[:300] if isinstance(data.get(b"warning message"), bytes) else ""
    interval = data.get(b"interval")
    if isinstance(interval, int) and 0 < interval < 7 * 86400:
        result.interval = interval
    min_int = data.get(b"min interval")
    if isinstance(min_int, int) and 0 < min_int < 7 * 86400:
        result.min_interval = min_int
    for key, attr in ((b"complete", "seeders"), (b"incomplete", "leechers")):
        val = data.get(key)
        if isinstance(val, int) and 0 <= val < 100_000_000:
            setattr(result, attr, val)
    peers = data.get(b"peers")
    if isinstance(peers, (bytes, list)):
        result.peers.extend(parse_peers(peers))
    peers6 = data.get(b"peers6")
    if isinstance(peers6, (bytes, list)):
        result.peers.extend(parse_peers(peers6, ipv6=True))
    # dedupe while keeping order
    seen: set[Peer] = set()
    unique: list[Peer] = []
    for peer in result.peers:
        if peer not in seen:
            seen.add(peer)
            unique.append(peer)
    result.peers = unique[:MAX_PEERS]
    return result


def _http_get(url: str, timeout: float) -> bytes:
    """Minimal HTTP/1.1 GET with deliberate safety properties.

    * IPv4 addresses are tried before IPv6 (IPv4-only networks are common and
      a broken IPv6 route must not kill the announce)
    * environment proxies are ignored (a proxy can log every tracker call)
    * redirects are refused (a tracker has no business redirecting us)
    * the body is capped at MAX_RESPONSE bytes
    """
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise TrackerError(f"unsupported tracker scheme {scheme!r}")
    host = parsed.hostname
    if not host:
        raise TrackerError("tracker URL has no host")
    port = parsed.port or (443 if scheme == "https" else 80)
    path = parsed.path or "/"
    if parsed.query:
        path += "?" + parsed.query
    try:
        infos = socket.getaddrinfo(host, port, socket.AF_UNSPEC, socket.SOCK_STREAM)
    except OSError as exc:
        raise TrackerError(f"cannot resolve tracker: {exc}") from None
    infos.sort(key=lambda info: 0 if info[0] == socket.AF_INET else 1)
    host_header = f"[{host}]" if ":" in host else host
    default_port = 443 if scheme == "https" else 80
    if port != default_port:
        host_header += f":{port}"
    payload = (
        f"GET {path} HTTP/1.1\r\n"
        f"Host: {host_header}\r\n"
        "User-Agent: TorrentGuard/1.0\r\n"
        "Accept: */*\r\n"
        "Accept-Encoding: identity\r\n"
        "Connection: close\r\n\r\n"
    ).encode("latin-1")
    last_exc: Exception | None = None
    for family, socktype, proto, _canon, sockaddr in infos[:4]:
        sock = None
        try:
            sock = socket.socket(family, socktype, proto)
            sock.settimeout(timeout)
            sock.connect(sockaddr)
            if scheme == "https":
                ctx = ssl.create_default_context()
                sock = ctx.wrap_socket(sock, server_hostname=host)
            sock.sendall(payload)
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
                if total > MAX_RESPONSE + 65536:
                    raise TrackerError("tracker response is too large")
            return _parse_http_response(b"".join(chunks))
        except (OSError, ssl.SSLError) as exc:
            last_exc = exc
            continue
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
    raise TrackerError(f"cannot reach tracker: {last_exc}")


def _parse_http_response(raw: bytes) -> bytes:
    head_end = raw.find(b"\r\n\r\n")
    if head_end < 0:
        raise TrackerError("tracker sent a malformed HTTP response")
    head = raw[:head_end].decode("latin-1", "replace").split("\r\n")
    status_parts = head[0].split(" ", 2)
    if len(status_parts) < 2 or not status_parts[1].isdigit():
        raise TrackerError("tracker sent a malformed HTTP status line")
    status = int(status_parts[1])
    if 300 <= status < 400:
        raise TrackerError(f"tracker tried to redirect us (HTTP {status}); refusing")
    if status != 200:
        raise TrackerError(f"tracker returned HTTP {status}")
    headers = {}
    for line in head[1:]:
        if ":" in line:
            key, val = line.split(":", 1)
            headers[key.strip().lower()] = val.strip()
    body = raw[head_end + 4:]
    if headers.get("transfer-encoding", "").lower() == "chunked":
        body = _dechunk(body)
    elif "content-length" in headers:
        try:
            want = int(headers["content-length"])
        except ValueError:
            raise TrackerError("tracker sent a bad Content-Length") from None
        if want < 0 or want > MAX_RESPONSE:
            raise TrackerError("tracker response is too large")
        body = body[:want]
    if len(body) > MAX_RESPONSE:
        raise TrackerError("tracker response is too large")
    return body


def _dechunk(data: bytes) -> bytes:
    out = bytearray()
    pos = 0
    while True:
        line_end = data.find(b"\r\n", pos)
        if line_end < 0:
            raise TrackerError("truncated chunked response")
        size_token = data[pos:line_end].split(b";")[0].strip()
        try:
            size = int(size_token, 16)
        except ValueError:
            raise TrackerError("bad chunk size") from None
        pos = line_end + 2
        if size == 0:
            return bytes(out)
        if len(out) + size > MAX_RESPONSE:
            raise TrackerError("tracker response is too large")
        out += data[pos:pos + size]
        pos += size + 2


def _http_announce_sync(url: str, query: str, timeout: float) -> AnnounceResult:
    sep = "&" if ("?" in url) else "?"
    started = time.monotonic()
    body = _http_get(url + sep + query, timeout)
    return _parse_http_body(body, url, started)


def _udp_connect(sock, host: str, port_num: int, timeout: float) -> int:
    """BEP 15 connect; retries with a fresh transaction id."""
    last = "no reply"
    for _attempt in range(3):
        txn = int.from_bytes(os.urandom(4), "big")
        request = struct.pack(">QII", UDP_PROTOCOL_ID, UDP_ACTION_CONNECT, txn)
        sock.settimeout(max(0.5, timeout / 3))
        try:
            sock.sendto(request, (host, port_num))
            reply, _ = sock.recvfrom(2048)
        except socket.timeout:
            last = "connect timed out"
            continue
        if len(reply) < 16:
            last = "short connect reply"
            continue
        action, rtxn, connection_id = struct.unpack(">IIQ", reply[:16])
        if action == UDP_ACTION_ERROR:
            raise TrackerError(
                "tracker error: " + reply[8:].decode("utf-8", "replace")[:200])
        if rtxn != txn:
            last = "transaction id mismatch"
            continue
        if action != UDP_ACTION_CONNECT:
            last = "unexpected action"
            continue
        return connection_id
    raise TrackerError(f"UDP tracker did not complete connect ({last})")


def _udp_announce_sync(url: str, info_hash: bytes, peer_id: bytes, *,
                       port: int, uploaded: int, downloaded: int, left: int,
                       event: str, numwant: int, timeout: float) -> AnnounceResult:
    """BEP 15 over a single outbound UDP socket.

    UDP is lossy: a single dropped datagram used to fail the whole announce
    (observed in the wild: the same tracker answered one attempt in 0.8 s and
    timed out on the next).  Both the connect and the announce are retried.
    """
    parsed = urlparse(url)
    host, port_num = parsed.hostname, parsed.port or 80
    if not host:
        raise TrackerError("UDP tracker URL has no host")
    try:
        host = socket.getaddrinfo(host, port_num, proto=socket.IPPROTO_UDP)[0][4][0]
    except OSError as exc:
        raise TrackerError(f"cannot resolve tracker: {exc}") from None
    started = time.monotonic()
    deadline = started + timeout
    last_error = "no reply"
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        for attempt in range(3):
            remaining = deadline - time.monotonic()
            if remaining <= 0.3:
                break
            try:
                connection_id = _udp_connect(
                    sock, host, port_num,
                    max(1.0, min(5.0, remaining / 2)))
            except TrackerError as exc:
                last_error = str(exc)
                continue
            txn = int.from_bytes(os.urandom(4), "big")
            # trackers that reject a big peer list get a smaller one on retry
            want = numwant if attempt == 0 else min(numwant, 50)
            request = struct.pack(
                ">QII20s20sQQQIIIiH",
                connection_id, UDP_ACTION_ANNOUNCE, txn, info_hash, peer_id,
                max(0, downloaded), max(0, left), max(0, uploaded),
                UDP_EVENT.get(event, 0), 0, 0,
                -1 if want < 0 else max(0, min(want, MAX_PEERS)),
                port & 0xFFFF,
            )
            remaining = max(0.8, deadline - time.monotonic())
            sock.settimeout(min(5.0, remaining))
            try:
                sock.sendto(request, (host, port_num))
                reply, _ = sock.recvfrom(8192)
            except socket.timeout:
                last_error = "announce timed out"
                continue
            if len(reply) < 8:
                last_error = "truncated announce reply"
                continue
            action, rtxn = struct.unpack(">II", reply[:8])
            if action == UDP_ACTION_ERROR:
                raise TrackerError(
                    "tracker error: " + reply[8:].decode("utf-8", "replace")[:200])
            if action != UDP_ACTION_ANNOUNCE:
                last_error = "unexpected action"
                continue
            if rtxn != txn:
                last_error = "transaction id mismatch"
                continue
            if len(reply) < 20:
                last_error = "truncated announce reply"
                continue
            interval, leechers, seeders = struct.unpack(">III", reply[8:20])
            return AnnounceResult(
                url=url, peers=parse_peers(reply[20:]),
                interval=interval if 0 < interval < 604800 else 1800,
                seeders=seeders, leechers=leechers,
                elapsed=time.monotonic() - started)
    raise TrackerError(f"UDP tracker timed out after 3 attempts ({last_error})")


async def announce(url: str, info_hash: bytes, peer_id: bytes, *, port: int = 0,
                   uploaded: int = 0, downloaded: int = 0, left: int = 0,
                   event: str = "started", numwant: int = DEFAULT_NUMWANT,
                   timeout: float = 15.0) -> AnnounceResult:
    """Announce to one tracker. Returns a result; raises TrackerError."""
    scheme = urlparse(url).scheme.lower()
    if scheme == "udp":
        return await asyncio.wait_for(asyncio.to_thread(
            _udp_announce_sync, url, info_hash, peer_id, port=port,
            uploaded=uploaded, downloaded=downloaded, left=left,
            event=event, numwant=numwant, timeout=timeout),
            timeout=timeout + 3)
    if scheme in ("http", "https"):
        query = build_query(info_hash, peer_id, port=port, uploaded=uploaded,
                            downloaded=downloaded, left=left, event=event,
                            numwant=numwant)
        return await asyncio.wait_for(
            asyncio.to_thread(_http_announce_sync, url, query, timeout),
            timeout=timeout + 3)
    raise TrackerError(f"unsupported tracker scheme {scheme!r}")


async def announce_all(urls: list[str], info_hash: bytes, peer_id: bytes, *,
                       timeout: float = 15.0, **kw) -> list[AnnounceResult]:
    """Announce to every tracker in parallel; failures returned, not raised."""
    if not urls:
        return []
    tasks = [announce(u, info_hash, peer_id, timeout=timeout, **kw) for u in urls]
    raw = await asyncio.gather(*tasks, return_exceptions=True)
    out: list[AnnounceResult] = []
    for url, res in zip(urls, raw):
        if isinstance(res, AnnounceResult):
            out.append(res)
        elif isinstance(res, BaseException):
            out.append(AnnounceResult(url=url,
                                      failure=f"{type(res).__name__}: {res}"[:300]))
    return out
