"""Network shield: prove the attack surface, and keep traffic where it belongs.

Three jobs:

1. **No attack surface.**  A torrent client that listens on a port is a
   remotely reachable parser.  This client never listens; `listening_sockets()`
   and `our_listening_sockets()` let the app *prove* that on its own process
   (`/proc/self/fd` -> socket inodes -> `/proc/net/tcp*` LISTEN rows).

2. **No leaks.**  Optional VPN binding: the engine is given the interface's
   IPv4 address as `local_addr`, so the OS cannot send a packet out of any
   other interface.  If the interface loses its address, the guard fails
   closed and the session stops instead of falling back to the bare uplink.

3. **Honest reporting.**  The GUI shows exactly which interface is in use and
   which peers were dropped as non-routable (trackers can return private
   addresses to probe your LAN; those are filtered before any connect).

Interface data comes from `/sys`, `/proc` and `ioctl`, not from parsing the
output of `ip`, so there is no shell involved and nothing to poison via PATH.
"""

from __future__ import annotations

try:
    import fcntl
except ImportError:            # Windows: no POSIX ioctl/fcntl
    fcntl = None
import ipaddress
import os
import socket
import struct
from dataclasses import dataclass, field

__all__ = [
    "Iface",
    "interfaces",
    "local_ipv4",
    "default_iface",
    "vpn_candidates",
    "make_vpn_guard",
    "bind_address_for",
    "listening_sockets",
    "our_listening_sockets",
    "audit",
    "InterfaceError",
]

SIOCGIFFLAGS = 0x8913
SIOCGIFADDR = 0x8915
IFF_UP = 0x1
IFF_RUNNING = 0x40
IFF_LOOPBACK = 0x8
IFF_POINTOPOINT = 0x10

VPN_PREFIXES = ("tun", "tap", "wg", "ppp", "utun", "ipsec", "nordlynx",
                "proton", "mullvad", "ivpn", "surfshark", "airvpn", "windscribe")
MESH_PREFIXES = ("tailscale", "zt", "nebula", "hamachi")
WIFI_PREFIXES = ("wl", "wlan", "wlp")
ETHER_PREFIXES = ("en", "eth", "eno", "enp", "ens")


class InterfaceError(RuntimeError):
    pass


@dataclass(slots=True)
class Iface:
    name: str
    index: int
    up: bool
    running: bool
    loopback: bool
    point_to_point: bool
    ipv4: list[str] = field(default_factory=list)
    ipv6: list[str] = field(default_factory=list)
    default: bool = False
    kind: str = "other"

    @property
    def is_vpn(self) -> bool:
        return self.kind == "vpn"

    @property
    def is_mesh(self) -> bool:
        return self.kind == "mesh"


def _kind(name: str) -> str:
    low = name.lower()
    if low == "lo":
        return "loopback"
    if low.startswith(VPN_PREFIXES):
        return "vpn"
    if low.startswith(MESH_PREFIXES):
        return "mesh"
    if low.startswith(WIFI_PREFIXES):
        return "wifi"
    if low.startswith(ETHER_PREFIXES):
        return "ethernet"
    return "other"


def local_ipv4(name: str) -> str | None:
    """IPv4 address of an interface via ioctl (no subprocess, no parsing)."""
    if fcntl is None:
        return None
    sock = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        ifreq = struct.pack("256s", name[:15].encode("utf-8"))
        res = fcntl.ioctl(sock.fileno(), SIOCGIFADDR, ifreq)
        return socket.inet_ntoa(res[20:24])
    except (OSError, struct.error):
        return None
    finally:
        if sock is not None:
            sock.close()


def _flags(name: str) -> int:
    if fcntl is None:
        return 0
    sock = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        ifreq = struct.pack("256s", name[:15].encode("utf-8"))
        res = fcntl.ioctl(sock.fileno(), SIOCGIFFLAGS, ifreq)
        return struct.unpack("H", res[16:18])[0]
    except (OSError, struct.error):
        return 0
    finally:
        if sock is not None:
            sock.close()


def _default_iface(sys_net: str = "/proc/net/route") -> str | None:
    try:
        with open(sys_net, "r", encoding="ascii", errors="replace") as fh:
            next(fh, None)
            best: tuple[int, str] | None = None
            for line in fh:
                parts = line.split()
                if len(parts) < 8:
                    continue
                iface, dest, _gw, flags, _ref, _use, metric, _mask = parts[:8]
                if dest != "00000000":
                    continue
                try:
                    if not int(flags, 16) & 0x1:
                        continue
                    m = int(metric)
                except ValueError:
                    continue
                if best is None or m < best[0]:
                    best = (m, iface)
            return best[1] if best else None
    except OSError:
        return None


def _ipv6_by_iface(sys_path: str = "/proc/net/if_inet6") -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    try:
        with open(sys_path, "r", encoding="ascii", errors="replace") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) < 6:
                    continue
                hexaddr, _idx, _plen, _scope, _flags, name = parts[:6]
                try:
                    addr = str(ipaddress.IPv6Address(int(hexaddr, 16)))
                except ValueError:
                    continue
                out.setdefault(name, []).append(addr)
    except OSError:
        pass
    return out


def interfaces(*, sys_net: str = "/sys/class/net",
               route_file: str = "/proc/net/route",
               if_inet6: str = "/proc/net/if_inet6") -> list[Iface]:
    """Enumerate interfaces from /sys + /proc (testable with fake roots)."""
    names: list[str] = []
    try:
        names = sorted(os.listdir(sys_net))
    except OSError as exc:
        raise InterfaceError(f"cannot list interfaces: {exc}") from None
    default = _default_iface(route_file) if os.path.exists(route_file) else None
    v6 = _ipv6_by_iface(if_inet6) if os.path.exists(if_inet6) else {}
    try:
        index_map = dict(socket.if_nameindex())
    except OSError:
        index_map = {}
    out: list[Iface] = []
    for name in names:
        up = running = False
        try:
            with open(os.path.join(sys_net, name, "operstate"), "r") as fh:
                state = fh.read().strip()
            up = state in ("up", "unknown")
            running = state == "up"
        except OSError:
            pass
        flags = _flags(name) if os.path.exists("/proc/net/route") else 0
        if flags:
            up = bool(flags & IFF_UP)
            running = bool(flags & IFF_RUNNING)
        ipv4_addr = local_ipv4(name)
        out.append(Iface(
            name=name, index=index_map.get(name, 0), up=up, running=running,
            loopback=bool(flags & IFF_LOOPBACK) if flags else name == "lo",
            point_to_point=bool(flags & IFF_POINTOPOINT) if flags else False,
            ipv4=[ipv4_addr] if ipv4_addr else [], ipv6=v6.get(name, []),
            default=(name == default), kind=_kind(name)))
    return out


def default_iface() -> str | None:
    if os.name == "nt":
        return "lan" if any(i.name == "lan" for i in interfaces()) else None
    return _default_iface()


def vpn_candidates(*, include_mesh: bool = False) -> list[Iface]:
    out = []
    for iface in interfaces():
        if not iface.up or iface.loopback or not iface.ipv4:
            continue
        if iface.is_vpn or (include_mesh and iface.is_mesh):
            out.append(iface)
    return out


def bind_address_for(name: str) -> str:
    """IPv4 address to bind outbound sockets to for an interface."""
    iface = next((i for i in interfaces() if i.name == name), None)
    if iface is None:
        raise InterfaceError(f"no such interface: {name}")
    if not iface.ipv4:
        raise InterfaceError(f"interface {name} has no IPv4 address")
    return iface.ipv4[0]


def make_vpn_guard(iface_name: str | None, *, require: bool = True):
    """Return a callable() -> (ok, reason) suitable for EngineConfig.vpn_check."""
    def check() -> tuple[bool, str]:
        if not iface_name:
            if require:
                return False, "no VPN interface selected"
            return True, "VPN guard off"
        try:
            iface = next((i for i in interfaces() if i.name == iface_name), None)
        except InterfaceError as exc:
            return False, str(exc)
        if iface is None:
            return False, f"interface {iface_name} disappeared"
        if not iface.up:
            return False, f"interface {iface_name} is down"
        if not iface.ipv4:
            return False, f"interface {iface_name} lost its IPv4 address"
        default = default_iface()
        if default == iface_name:
            return True, f"bound to {iface_name} ({iface.ipv4[0]}), it is the default route"
        return True, f"bound to {iface_name} ({iface.ipv4[0]})"
    return check


# --------------------------------------------------------------------------
# Attack-surface audit
# --------------------------------------------------------------------------

def _hex_to_addr(hexaddr: str) -> str:
    ip_hex, _port_hex = hexaddr.split(":")
    if len(ip_hex) == 8:
        raw = bytes.fromhex(ip_hex)[::-1]
        return socket.inet_ntoa(raw)
    raw = b"".join(bytes.fromhex(ip_hex[i:i + 8])[::-1] for i in range(0, 32, 8))
    return socket.inet_ntop(socket.AF_INET6, raw)


def listening_sockets() -> list[dict]:
    """All LISTEN sockets on the machine (state 0A) from /proc/net/tcp."""
    found: list[dict] = []
    for path, family in (("/proc/net/tcp", 4), ("/proc/net/tcp6", 6)):
        try:
            with open(path, "r", encoding="ascii", errors="replace") as fh:
                next(fh, None)
                for line in fh:
                    parts = line.split()
                    if len(parts) < 10 or parts[3] != "0A":
                        continue
                    addr_hex, port_hex = parts[1].split(":")
                    try:
                        addr = _hex_to_addr(parts[1])
                        port = int(port_hex, 16)
                        inode = int(parts[9])
                    except (ValueError, OSError):
                        continue
                    found.append({"addr": addr, "port": port,
                                  "inode": inode, "family": family})
        except OSError:
            continue
    return found


def _our_socket_inodes() -> dict[int, int]:
    """Map socket inode -> fd for this process."""
    out: dict[int, int] = {}
    here = "/proc/self/fd"
    try:
        for entry in os.listdir(here):
            try:
                target = os.readlink(os.path.join(here, entry))
            except OSError:
                continue
            if target.startswith("socket:["):
                try:
                    inode = int(target[8:-1])
                    out[inode] = int(entry)
                except ValueError:
                    continue
    except OSError:
        pass
    return out


def our_listening_sockets() -> list[dict]:
    """LISTEN sockets owned by this process. Must always be empty."""
    mine = _our_socket_inodes()
    return [s for s in listening_sockets() if s["inode"] in mine]


def audit(require_vpn: bool = False, vpn_iface: str | None = None) -> dict:
    """A one-shot, human-readable safety report for the UI."""
    try:
        ifaces = interfaces()
    except InterfaceError:
        ifaces = []
    default = next((i.name for i in ifaces if i.default), None)
    vpns = [i for i in ifaces if i.is_vpn and i.up and i.ipv4]
    mesh = [i for i in ifaces if i.is_mesh and i.up]
    listen = our_listening_sockets()
    all_listen = listening_sockets()
    result = {
        "listening_sockets": listen,
        "listening_all": len(all_listen),
        "no_listener": not listen,
        "interfaces": [
            {"name": i.name, "kind": i.kind, "up": i.up, "ipv4": i.ipv4,
             "default": i.default} for i in ifaces],
        "default_iface": default,
        "vpn_ifaces": [i.name for i in vpns],
        "mesh_ifaces": [i.name for i in mesh],
        "vpn_required": require_vpn,
        "vpn_iface": vpn_iface,
    }
    if require_vpn:
        ok, reason = make_vpn_guard(vpn_iface, require=True)()
        result["vpn_ok"] = ok
        result["vpn_reason"] = reason
    else:
        result["vpn_ok"] = True
        result["vpn_reason"] = "VPN binding not enabled"
    notes: list[str] = []
    if listen:
        notes.append("something in this process is listening on a port!")
    if default and default.startswith(("wl", "en", "eth")):
        notes.append(f"traffic leaves via the plain uplink ({default}); "
                     "peers and trackers can see your IP")
    if not vpns:
        notes.append("no anonymity VPN interface detected (tun/wg/etc.); "
                     "mesh VPNs such as Tailscale are left alone and are not "
                     "used for torrent traffic")
    result["notes"] = notes
    return result
