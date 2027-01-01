"""Synthetic 20H392 installer records. No firmware, native libraries or USB."""
import hashlib
from pathlib import Path
import struct
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from install_metadata import PAGE, boot_verifier, check_chunks, digest_records, install_ids

PATH = "/usr/lib/dyld"
ROW = b"    dyld        xattrsdigest=authapfs.72 \\\n                inode=71 siblingid=0 nxattr=2\n"
TREE = (b"# root\n# ./usr/libexec\n" + ROW + b"# ./usr/lib\nlib type=dir\n" + ROW +
        b"# ./usr/lib/subdir\n" + ROW + b"# ./usr/lib\n..\n")


def database(rows):
    db = bytearray(3 * PAGE)
    struct.pack_into("<III", db, 0, 0x53162, 3, PAGE)
    struct.pack_into("<4IHH", db, PAGE, 1, 0, 0, 1, 22, PAGE - 12)
    base = 2 * PAGE
    struct.pack_into("<4IHH", db, base, 2, 0, 0, 2, 20 + 2 * len(rows), PAGE - 64 * len(rows))
    for i, (stream, offset, blocks, digest) in enumerate(rows):
        at = PAGE - 64 * (i + 1)
        struct.pack_into("<H", db, base + 20 + 2 * i, at)
        struct.pack_into("<IIBQQHB32sB", db, base + at, 16, 36, 0, stream, offset,
                         blocks, 32, digest, 0)
    return db


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.data = b"x" * PAGE + b"tail"
        self.first = hashlib.sha256(self.data[:PAGE]).digest()
        self.last = hashlib.sha256(b"tail" + bytes(4092)).digest()
        self.rows = [(72, 0, 4, self.first), (72, PAGE, 1, self.last)]

    def test_directory_and_exact_name(self):
        self.assertEqual(install_ids(TREE, PATH), (71, 72))
        for other in ("/usr/lib/dyl", "/usr/lib./dyld", "/missing/dyld", "/usr/lib/dyld."):
            with self.subTest(path=other), self.assertRaises(ValueError):
                install_ids(TREE, other)
        for replacement in (b"", ROW * 2, ROW.replace(b"dyld", b"dyld2")):
            with self.assertRaisesRegex(ValueError, "ambiguous"):
                install_ids(TREE.replace(b"lib type=dir\n" + ROW, b"lib type=dir\n" + replacement), PATH)
        with self.assertRaisesRegex(ValueError, "truncated"):
            install_ids(TREE.split(b"# ./usr/lib/subdir")[0], PATH)

    def test_logical_chunks_only(self):
        db = database(self.rows + [(73, 0, 1, bytes(32)), (72, 1, 4, bytes(32))])
        records = digest_records(db, [72])
        self.assertEqual(records, {72: {0: (PAGE, self.first), PAGE: (4096, self.last)}})
        check_chunks(self.data, records[72])
        with self.assertRaisesRegex(ValueError, "duplicate"):
            digest_records(database(self.rows * 2), [72])

    def test_wrong_or_missing_chunk(self):
        for rows in (self.rows[:1], self.rows + [(72, 2 * PAGE, 1, self.last)],
                     [self.rows[0], (72, 2 * PAGE, 1, self.last)],
                     [self.rows[0], (72, PAGE, 4, self.last)],
                     [self.rows[0], (72, PAGE, 1, hashlib.sha256(b"tail").digest())]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                check_chunks(self.data, digest_records(database(rows), [72])[72])
        with self.assertRaises(ValueError):
            check_chunks(b"", {})

    def test_damaged_database(self):
        db = database(self.rows)
        for bad in (db[:-1], db[:PAGE], db[PAGE:]):
            with self.assertRaises(ValueError):
                digest_records(bad, [72])
        for at in (0, 4, 8, PAGE, 2 * PAGE + 12, 2 * PAGE + 16, 2 * PAGE + 18,
                   2 * PAGE + 20, -64, -60, -56, -39, -37):
            bad = db.copy()
            bad[at] ^= 1
            with self.subTest(offset=at), self.assertRaises(ValueError):
                digest_records(bad, [72])

    def test_boot_file_identity(self):
        with patch("install_metadata.unpack_metadata", return_value=(database(self.rows), TREE)):
            verify = boot_verifier(None, None, [PATH])
        with patch("builtins.print"):
            verify(PATH, 71, 72, self.data)
        for inode, stream in ((70, 72), (71, 70), (72, 71)):
            with self.assertRaisesRegex(ValueError, "inode or stream"):
                verify(PATH, inode, stream, self.data)
        with self.assertRaisesRegex(ValueError, "mismatch at 0x4000"):
            verify(PATH, 71, 72, self.data[:-1] + b"x")
