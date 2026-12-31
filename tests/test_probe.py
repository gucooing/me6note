import gzip
from pathlib import Path
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from check_board import BOARD, boot_dtb, decode_adt
from ram_probe import marked_image


def fixture():
    kernel = gzip.compress(bytes(56) + b"ARM\x64" + bytes(4))
    kernel += struct.pack(">II", 0xd00dfeed, 40) + bytes(32)
    buf = bytearray(BOARD["m1721"]["boot_bytes"])
    struct.pack_into("<8s9I", buf, 0, b"ANDROID!", len(kernel), 0x80008000, 8, 0x81000000,
                     0, 0, 0x80000100, 2048, 0)
    buf[64:69] = b"quiet"
    buf[2048:2048 + len(kernel)] = kernel
    buf[4096:4104] = b"testdisk"
    return bytes(buf)


class ProbeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = fixture()

    def test_control_image_keeps_android_payload(self):
        result = marked_image(self.raw, "aabbccddeeff")
        self.assertIn(b"quiet androidboot.m1721probe=aabbccddeeff\0", result[:576])
        self.assertEqual(len(result), 6144)
        self.assertEqual(result[576:], self.raw[576:6144])

    def test_reject_wrong_partition_size(self):
        with self.assertRaisesRegex(ValueError, "32 MiB"):
            boot_dtb(self.raw[:2048])

    def test_reject_mismatched_header(self):
        for offset in (12, 20, 32, 36, 40):
            with self.subTest(offset=offset):
                raw = bytearray(self.raw)
                raw[offset] ^= 1
                with self.assertRaises(ValueError):
                    boot_dtb(bytes(raw))

    def test_refuse_unexpected_tail(self):
        with self.assertRaisesRegex(ValueError, "unexpected tail"):
            marked_image(self.raw[:-1] + b"1", "0123456789ab")

    def test_reject_bad_marker(self):
        with self.assertRaisesRegex(ValueError, "invalid marker"):
            marked_image(self.raw, "not-a-token!")

    def test_reject_truncated_adt(self):
        record = struct.pack("<II32sI", 1, 0, b"name", 12) + b"device-tree\0"
        self.assertIn("/device-tree", decode_adt(record))
        with self.assertRaisesRegex(ValueError, "short ADT"):
            decode_adt(record[:-1])


if __name__ == "__main__":
    unittest.main()
