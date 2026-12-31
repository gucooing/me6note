"""Geometry of a root container, independent of the outer IPSW or GPT."""
from pathlib import Path
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from root_volumes import apfs_size


class VolumeTests(unittest.TestCase):
    def test_apfs_extent_excludes_partition_table(self):
        extent = 5234 << 20
        header = bytes(32) + struct.pack("<4sIQ", b"NXSB", 4096, extent // 4096)
        self.assertEqual(apfs_size(header, extent), extent)
        with self.assertRaisesRegex(ValueError, "extent"):
            apfs_size(header, extent + 67 * 512)

    def test_reject_invalid_container(self):
        for header in (bytes(47), bytes(48),
                       bytes(32) + struct.pack("<4sIQ", b"NXSB", 512, 8),
                       bytes(32) + struct.pack("<4sIQ", b"NXSB", 4096, 0)):
            with self.subTest(header=header), self.assertRaises(ValueError):
                apfs_size(header, 4096)
