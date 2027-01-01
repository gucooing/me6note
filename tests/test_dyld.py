"""Synthetic data only. No IPSW, USB, network or native decompressor."""
import hashlib
import io
from pathlib import Path
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from apfs_boot_files import records
from check_dyld import BASE, BLOCK, CHUNK, PAGE, mappings, read_stream, resource, sealed_pages


class DyldTests(unittest.TestCase):
    def test_hashed_filesystem_children(self):
        def node(level, data):
            b = bytearray(BLOCK)
            end = BLOCK - (40 if level else 0)
            struct.pack_into("<HHIHH", b, 32, 0x19 if level else 0x1a, level, 1, 0, 8)
            struct.pack_into("<4HQ", b, 56, 0, 8, len(data), len(data), 13 << 60 | 7)
            b[end-len(data):end] = data
            return b
        leaf = node(0, b"value")
        root = node(1, struct.pack("<Q", 5) + hashlib.sha256(leaf).digest())
        fetch = {1203: root, 1208: leaf}.__getitem__
        digest = hashlib.sha256(root).digest()
        self.assertEqual(list(records(fetch, 1203, 7, digest=digest)), [(13, b"", b"value")])
        leaf[-1] ^= 1
        with self.assertRaisesRegex(ValueError, "hash mismatch"):
            list(records(fetch, 1203, 7, digest=digest))
        with self.assertRaises(ValueError):
            list(records(fetch, 1203, 7))

    def test_resource(self):
        body = b"\xff" + b"b" * CHUNK + b"ZBM\t"
        table = struct.pack("<3I", 12, 13 + CHUNK, 12 + len(body))
        def inflate(piece, n):
            self.assertEqual((piece, n), (b"ZBM\t", PAGE))
            return bytes(n)
        self.assertEqual(list(resource(table + body, CHUNK + PAGE, inflate)), [b"b" * CHUNK, bytes(PAGE)])
        for i in (0, 4, 8):
            bad = bytearray(table + body)
            bad[i] ^= 1
            with self.subTest(offset=i), self.assertRaises(ValueError):
                list(resource(bad, CHUNK + PAGE, inflate))

    def test_sealed_file_hash_coverage(self):
        block = b"a" * PAGE
        hashes = [(0, hashlib.sha256(block).digest()), (PAGE, hashlib.sha256(bytes(PAGE)).digest())]
        check = lambda digests: list(sealed_pages([block + bytes(PAGE)], iter(digests), 2 * PAGE))
        self.assertEqual(check(hashes), [(0, block, hashes[0][1]), (PAGE, bytes(PAGE), hashes[1][1])])
        for damaged in (hashes[:1], hashes[::-1], hashes + hashes, [(0, bytes(32)), hashes[1]]):
            with self.assertRaises(ValueError):
                check(damaged)

    def test_fragmented_stream(self):
        disk = io.BytesIO(bytes(BLOCK) + b"a" * BLOCK + b"b" * BLOCK)
        runs = [(0, BLOCK, 2), (BLOCK, BLOCK, 1)]
        self.assertEqual(read_stream(disk, runs, 3), b"b" * BLOCK + b"a" * BLOCK)
        for bad in ([], runs[::-1], [(0, BLOCK, 3)], [(0, BLOCK - 1, 1)], [(0, BLOCK, 0)]):
            with self.assertRaises(ValueError):
                read_stream(disk, bad, 3)

    def test_arm64_mapping(self):
        head = bytearray(PAGE)
        struct.pack_into("<16sII", head, 0, b"dyld_v1   arm64", 512, 1)
        struct.pack_into("<QQ", head, 40, PAGE, PAGE)
        struct.pack_into("<I", head, 216, 2)
        struct.pack_into("<Q", head, 224, BASE)
        struct.pack_into("<3QII", head, 512, BASE, PAGE, 0, 5, 5)
        self.assertEqual(mappings(head, PAGE*2, BASE), [(BASE, BASE + PAGE, 5)])
        for at in (11, 16, 20, 40, 48, 216, 224, 512, 520, 528, 536, 540):
            bad = head.copy()
            bad[at] ^= 1
            with self.subTest(offset=at), self.assertRaises(ValueError):
                mappings(bad, PAGE*2, BASE)
