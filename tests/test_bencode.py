import unittest

from torrentguard import bencode
from torrentguard.bencode import BencodeError


class TestRoundTrip(unittest.TestCase):
    def test_scalars(self):
        self.assertEqual(bencode.decode(b"i42e"), 42)
        self.assertEqual(bencode.decode(b"i-7e"), -7)
        self.assertEqual(bencode.decode(b"i0e"), 0)
        self.assertEqual(bencode.decode(b"4:spam"), b"spam")
        self.assertEqual(bencode.decode(b"0:"), b"")

    def test_containers(self):
        self.assertEqual(bencode.decode(b"l4:spami3ee"), [b"spam", 3])
        self.assertEqual(bencode.decode(b"d3:cow3:moo4:spam4:eggse"),
                         {b"cow": b"moo", b"spam": b"eggs"})
        self.assertEqual(bencode.decode(b"le"), [])
        self.assertEqual(bencode.decode(b"de"), {})

    def test_canonical_key_order(self):
        self.assertEqual(bencode.encode({b"zzz": 1, b"aaa": 2}),
                         b"d3:aaa i2e3:zzz i1ee".replace(b" ", b""))
        self.assertEqual(bencode.encode({"name": "x", "len": 3}),
                         b"d3:len i3e4:name1:xe".replace(b" ", b""))

    def test_str_keys_and_nested(self):
        obj = {b"a": [1, {b"b": b"c"}], b"d": b""}
        self.assertEqual(bencode.decode(bencode.encode(obj)), obj)


class TestHostileInput(unittest.TestCase):
    def test_trailing_data_rejected(self):
        with self.assertRaises(BencodeError):
            bencode.decode(b"i1ei2e")

    def test_truncated(self):
        for bad in (b"", b"i", b"i12", b"4:sp", b"l", b"d", b"d3:key"):
            with self.assertRaises(BencodeError, msg=bad):
                bencode.decode(bad)

    def test_deep_nesting_rejected(self):
        with self.assertRaises(BencodeError):
            bencode.decode(b"l" * 5000 + b"e" * 5000)

    def test_duplicate_keys_rejected(self):
        with self.assertRaises(BencodeError):
            bencode.decode(b"d1:ai1e1:ai2ee")

    def test_non_bytes_dict_key_rejected(self):
        with self.assertRaises(BencodeError):
            bencode.decode(b"di1ei2ee")

    def test_absurd_string_length(self):
        with self.assertRaises(BencodeError):
            bencode.decode(b"99999999999:x")

    def test_huge_int_rejected(self):
        with self.assertRaises(BencodeError):
            bencode.decode(b"i" + b"9" * 40 + b"e")

    def test_bool_rejected_on_encode(self):
        with self.assertRaises(BencodeError):
            bencode.encode({b"x": True})

    def test_bad_length_token(self):
        with self.assertRaises(BencodeError):
            bencode.decode(b"1x:a")

    def test_total_value_count_is_capped(self):
        from unittest import mock
        with mock.patch.object(bencode, "MAX_NODES", 4):
            with self.assertRaises(BencodeError):
                bencode.decode(b"l1:a1:b1:c1:d1:ee")


class TestPrefix(unittest.TestCase):
    def test_prefix_stops_at_value(self):
        value, used = bencode.decode_prefix(b"i42eGARBAGE")
        self.assertEqual(value, 42)
        self.assertEqual(used, 4)

    def test_prefix_nested(self):
        value, used = bencode.decode_prefix(b"d1:ai1eeextra")
        self.assertEqual(value, {b"a": 1})
        self.assertEqual(used, 8)

    def test_top_level_value_spans_are_raw_offsets(self):
        raw = b"d4:infod4:name1:xe4:meta1:ye"
        value, spans = bencode.decode_with_spans(raw)
        self.assertEqual(value, {b"info": {b"name": b"x"}, b"meta": b"y"})
        start, end = spans[b"info"]
        self.assertEqual(raw[start:end], b"d4:name1:xe")
        start, end = spans[b"meta"]
        self.assertEqual(raw[start:end], b"1:y")

    def test_spans_keep_noncanonical_info_bytes(self):
        raw = b"d4:infod4:name1:x3:zzz1:yee"
        _value, spans = bencode.decode_with_spans(raw)
        start, end = spans[b"info"]
        self.assertEqual(raw[start:end], b"d4:name1:x3:zzz1:ye")


if __name__ == "__main__":
    unittest.main()
