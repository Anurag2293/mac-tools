"""Frame format inside the relay session: u32 header length, JSON header, raw bytes (relay.pack/unpack),
and the limits the Mac and the app share. relay/test covers the encrypted session itself."""
import json
import re
import struct
import sys
import unittest

from hubenv import HUB_PATH, ferryd

sys.path.insert(0, str(HUB_PATH.parent))
import relay  # noqa: E402

ANDROID = HUB_PATH.parents[1] / "android/src/com/anurag/ferry"


def raw_frame(header, data=b""):
    h = json.dumps(header).encode() if not isinstance(header, bytes) else header
    return struct.pack(">I", len(h)) + h + data


class Pack(unittest.TestCase):
    def test_wire_layout_is_big_endian_length_prefix(self):
        self.assertEqual(relay.pack({"t": "x"}, b"ZZ"), raw_frame({"t": "x", "size": 2}, b"ZZ"))
        self.assertEqual(relay.pack({"t": "ping"}), raw_frame({"t": "ping"}))

    def test_data_adds_size_without_mutating_the_callers_dict(self):
        hdr = {"t": "file", "size": 999}
        self.assertEqual(relay.unpack(relay.pack(hdr, b"12345")), ({"t": "file", "size": 5}, b"12345"))
        self.assertEqual(hdr, {"t": "file", "size": 999})

    def test_non_ascii_header_roundtrips(self):
        text = "日本語 ✓ \U0001f600"
        self.assertEqual(relay.unpack(relay.pack({"t": "clip", "text": text}))[0]["text"], text)

    def test_empty_data_is_announced_and_read_as_none(self):
        self.assertEqual(relay.unpack(relay.pack({"t": "file"}, b"")), ({"t": "file", "size": 0}, None))


class Unpack(unittest.TestCase):
    def test_wrong_size_is_rejected(self):
        for size, data in ((3, b"ab"), (1, b"ab"), (-1, b""), (0, b"x")):
            with self.subTest(size=size), self.assertRaisesRegex(ValueError, "size mismatch"):
                relay.unpack(raw_frame({"t": "file", "size": size}, data))

    def test_malformed_frames_raise(self):
        # Whatever it raises, RelayLink drops the session and reconnects.
        for frame in (b"", b"\0\0", raw_frame(b"{not json"), raw_frame(b'{"t": "\xff"}'), raw_frame(b"[1, 2]"),
                      raw_frame(b"null"), raw_frame(b'{"size": null}'), raw_frame(b'{"size": "lots"}'),
                      struct.pack(">I", 50) + b'{"t":'):
            with self.subTest(frame=frame), self.assertRaises(Exception):
                relay.unpack(frame)


class Constants(unittest.TestCase):
    def test_largest_image_fits_in_one_message(self):
        self.assertEqual(ferryd.MAX_IMAGE, 25 << 20)
        self.assertLess(ferryd.MAX_IMAGE, relay.MAX_MESSAGE)

    def test_piece_size_matches_the_app(self):
        java = (ANDROID / "RelaySession.java").read_text()
        kib = re.search(r"PIECE = (\d+) << 10", java)
        self.assertIsNotNone(kib, "PIECE not found in RelaySession.java")
        self.assertEqual(relay.PIECE, int(kib[1]) << 10)


if __name__ == "__main__":
    unittest.main()
