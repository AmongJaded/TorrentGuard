import os
import socket
import tempfile
import unittest

from torrentguard import netshield


class TestWindowsNames(unittest.TestCase):
    def test_windows_adapter_names_classify(self):
        self.assertEqual(netshield._kind("NordLynx"), "vpn")
        self.assertEqual(netshield._kind("OpenVPN TAP-Windows6"), "vpn")
        self.assertEqual(netshield._kind("Wi-Fi"), "wifi")
        self.assertEqual(netshield._kind("Ethernet 2"), "ethernet")
        self.assertEqual(netshield._kind("Tailscale"), "mesh")


class TestInterfaceParsing(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="tg-net-")
        for name, state in (("lo", "unknown"), ("wlan0", "up"), ("wg0", "unknown"),
                            ("tailscale0", "unknown"), ("enp1s0", "down")):
            d = os.path.join(self.root, name)
            os.makedirs(d)
            with open(os.path.join(d, "operstate"), "w") as fh:
                fh.write(state + "\n")
        self.route = os.path.join(self.root, "route")
        with open(self.route, "w") as fh:
            fh.write("Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\n")
            fh.write("wlan0\t00000000\t0101A8C0\t0003\t0\t0\t600\t00000000\n")
            fh.write("wg0\t00000000\t00000000\t0001\t0\t0\t50\t00000000\n")
        self.v6 = os.path.join(self.root, "if_inet6")
        with open(self.v6, "w") as fh:
            fh.write("00000000000000000000000000000001 01 80 10 80 lo\n")

    def test_kinds_and_default(self):
        ifaces = netshield.interfaces(sys_net=self.root, route_file=self.route,
                                      if_inet6=self.v6)
        names = {i.name: i for i in ifaces}
        self.assertEqual(names["lo"].kind, "loopback")
        self.assertTrue(names["lo"].loopback)
        self.assertEqual(names["wlan0"].kind, "wifi")
        self.assertEqual(names["wg0"].kind, "vpn")
        self.assertEqual(names["tailscale0"].kind, "mesh")
        # lowest metric default wins
        self.assertTrue(names["wg0"].default)
        self.assertFalse(names["wlan0"].default)
        self.assertFalse(names["enp1s0"].up)

    def test_ipv6_parsed(self):
        ifaces = netshield.interfaces(sys_net=self.root, route_file=self.route,
                                      if_inet6=self.v6)
        lo = [i for i in ifaces if i.name == "lo"][0]
        self.assertIn("::1", lo.ipv6)

    def test_real_interfaces(self):
        ifaces = netshield.interfaces()
        self.assertTrue(any(i.name == "lo" for i in ifaces))
        self.assertTrue(all(isinstance(i.up, bool) for i in ifaces))


class TestGuard(unittest.TestCase):
    def test_missing_iface_fails_closed(self):
        ok, reason = netshield.make_vpn_guard("definitelynotaniface")()
        self.assertFalse(ok)
        self.assertIn("disappeared", reason)

    def test_no_iface_with_require(self):
        ok, _ = netshield.make_vpn_guard(None, require=True)()
        self.assertFalse(ok)

    def test_no_iface_without_require(self):
        ok, _ = netshield.make_vpn_guard(None, require=False)()
        self.assertTrue(ok)

    def test_loopback_binding(self):
        # lo is always present and has 127.0.0.1: a real interface to bind to.
        try:
            addr = netshield.bind_address_for("lo")
        except netshield.InterfaceError:
            self.skipTest("no loopback IPv4")
        self.assertTrue(addr.startswith("127."))

    def test_bind_missing_raises(self):
        with self.assertRaises(netshield.InterfaceError):
            netshield.bind_address_for("nope0")


class TestListeningSockets(unittest.TestCase):
    def test_detects_a_listener_in_process(self):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        try:
            mine = netshield.our_listening_sockets()
            self.assertTrue(any(s["port"] == port for s in mine), mine)
            self.assertFalse(netshield.audit()["no_listener"])
        finally:
            srv.close()

    def test_no_listener_by_default(self):
        # The test process itself opens no listener unless it just made one.
        self.assertEqual(netshield.our_listening_sockets(), [])

    def test_audit_shape(self):
        report = netshield.audit(require_vpn=False)
        for key in ("listening_sockets", "interfaces", "default_iface",
                    "vpn_ifaces", "no_listener", "notes"):
            self.assertIn(key, report)
        self.assertIsInstance(report["notes"], list)


if __name__ == "__main__":
    unittest.main()
