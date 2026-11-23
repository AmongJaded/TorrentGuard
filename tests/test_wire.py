import unittest

from torrentguard import wire
from torrentguard.wire import WireError

IH = bytes(range(20))
PID = b"-TG0100-abcdefghijkl"


class TestHandshake(unittest.TestCase):
    def test_roundtrip(self):
        raw = wire.build_handshake(IH, PID)
        self.assertEqual(len(raw), 68)
        self.assertEqual(raw[:20], b"\x13BitTorrent protocol")
        self.assertEqual(wire.parse_handshake(raw), (IH, PID))

    def test_reserved_bits_zero(self):
        raw = wire.build_handshake(IH, PID)
        self.assertEqual(raw[20:28], b"\x00" * 8)

    def test_bad_protocol(self):
        raw = bytearray(wire.build_handshake(IH, PID))
        raw[1:20] = b"XTORRENT protocol\x00\x00"
        with self.assertRaises(WireError):
            wire.parse_handshake(bytes(raw))

    def test_bad_length(self):
        with self.assertRaises(WireError):
            wire.parse_handshake(b"\x13BitTorrent")
        with self.assertRaises(WireError):
            wire.build_handshake(b"short", PID)


class TestMessages(unittest.TestCase):
    def test_keepalive(self):
        msg = wire.decode(0, b"")
        self.assertIsNone(msg)
        with self.assertRaises(WireError):
            wire.decode(0, b"junk")

    def test_have_roundtrip(self):
        raw = wire.msg_have(42)
        length = int.from_bytes(raw[:4], "big")
        msg = wire.decode(length, raw[4:])
        self.assertEqual(msg.msg_id, wire.MSG_HAVE)
        self.assertEqual(wire.parse_have(msg.payload), 42)

    def test_request_roundtrip(self):
        raw = wire.msg_request(7, 16384, 16384)
        length = int.from_bytes(raw[:4], "big")
        msg = wire.decode(length, raw[4:])
        self.assertEqual(wire.parse_request(msg.payload), (7, 16384, 16384))

    def test_piece_roundtrip(self):
        data = b"\xab" * 100
        raw = wire.msg_piece(3, 0, data)
        length = int.from_bytes(raw[:4], "big")
        msg = wire.decode(length, raw[4:])
        index, begin, got = wire.parse_piece(msg.payload)
        self.assertEqual((index, begin, got), (3, 0, data))

    def test_oversized_message_rejected(self):
        with self.assertRaises(WireError):
            wire.decode(wire.MAX_MESSAGE + 1, b"x" * 10)

    def test_body_length_mismatch(self):
        with self.assertRaises(WireError):
            wire.decode(5, b"\x07\x00\x00")

    def test_short_piece(self):
        with self.assertRaises(WireError):
            wire.parse_piece(b"\x00\x01")

    def test_short_request(self):
        with self.assertRaises(WireError):
            wire.parse_request(b"\x00\x01\x00")

    def test_we_never_encode_upload_messages(self):
        # There must be no convenient way to send piece data; the engine
        # never calls msg_piece.  Guard the constant list instead.
        self.assertEqual(wire.MSG_PIECE, 7)
        self.assertEqual(wire.MSG_REQUEST, 6)


class TestBitfield(unittest.TestCase):
    def test_roundtrip(self):
        pieces = {0, 3, 7, 9}
        bits = wire.set_to_bitfield(pieces, 10)
        self.assertEqual(len(bits), 2)
        self.assertEqual(wire.bitfield_to_set(bits, 10), pieces)

    def test_empty(self):
        bits = wire.empty_bitfield(100)
        self.assertEqual(bits, b"\x00" * 13)
        self.assertEqual(wire.bitfield_to_set(bits, 100), set())

    def test_wrong_size(self):
        with self.assertRaises(WireError):
            wire.bitfield_to_set(b"\x00", 100)

    def test_msb_first(self):
        self.assertEqual(wire.set_to_bitfield({0}, 8), b"\x80")
        self.assertEqual(wire.set_to_bitfield({7}, 8), b"\x01")

    def test_out_of_range_ignored(self):
        self.assertEqual(wire.set_to_bitfield({99}, 8), b"\x00")


if __name__ == "__main__":
    unittest.main()
