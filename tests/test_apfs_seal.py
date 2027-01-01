"""Small synthetic 4 KiB images with an empty snapshot tree and a two-level object map."""
import hashlib
from pathlib import Path
import struct
import sys
import tempfile
import unittest
import uuid
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from apfs_seal import BLOCK, VolumeInfo, checkpoint_volumes, inspect_disk
from apfs_boot_files import inflate_resource, records
from test_volumes import apfs_blocks


def checksum(block):
    mask = (1 << 32) - 1
    words = struct.unpack_from("<1022I", block, 8)
    weighted = sum(i * n for i, n in enumerate(reversed(words), 1))
    struct.pack_into("<II", block, 0, mask - (weighted + sum(words)) % mask, weighted % mask or mask)
    return block


def fixture():
    blocks = list(map(bytearray, apfs_blocks())) + [bytearray(BLOCK) for _ in range(6)]
    nx, _, _, volume, snap, omap, index, leaf, meta, root = blocks
    struct.pack_into("<Q", nx, 8, 1)
    struct.pack_into("<I", nx, 24, 0x80000001)
    struct.pack_into("<Q", nx, 40, len(blocks) + 4)
    struct.pack_into("<IIQ", nx, 104, 4, 0, 10)
    struct.pack_into("<IIII", nx, 128, 2, 0, 0, 2)
    struct.pack_into("<Q", volume, 56, 0x28)
    struct.pack_into("<QQQQ", volume, 128, 5, 1203, 0, 4)
    struct.pack_into("<H", volume, 964, 0)
    struct.pack_into("<QQ", volume, 1024, 1201, 111)
    struct.pack_into("<QQIIHHI", snap, 8, 4, 10, 0x40000002, 16, 3, 0, 0)
    struct.pack_into("<QQII", omap, 8, 5, 12, 0x4000000b, 0)
    struct.pack_into("<Q", omap, 48, 6)
    struct.pack_into("<QQIIHHIHH", index, 8, 6, 12, 0x40000002, 11, 5, 1, 1, 0, 16)
    struct.pack_into("<HH", index, 56, 0, 8)
    struct.pack_into("<QQ", index, 72, 1201, 11)
    struct.pack_into("<Q", index, 4048, 7)
    struct.pack_into("<QQIIHHIHH", leaf, 8, 7, 12, 0x40000003, 11, 6, 0, 3, 0, 16)
    # A later transaction must not supersede the volume's mapping at xid 12.
    for i, (oid, xid, flags, address) in enumerate(((1201, 11, 0, 8), (1203, 11, 8, 9), (1203, 13, 0, 99))):
        struct.pack_into("<HH", leaf, 56 + 4 * i, 16 * i, 16 * (i + 1))
        struct.pack_into("<QQ", leaf, 72 + 16 * i, oid, xid)
        struct.pack_into("<IIQ", leaf, BLOCK - 16 * (i + 1), flags, BLOCK, address)
    struct.pack_into("<QQ6IQ", meta, 8, 1201, 11, 30, 0, 2, 0, 1, 128, 0)
    struct.pack_into("<H", root, 32, 0x19)
    meta[128:160] = hashlib.sha256(root).digest()
    blob = struct.pack("<4I", 2, 0, 1, 32) + meta[128:160] + bytes(160)
    for block in blocks[:-1]:
        checksum(block)
    # The ring wrapped. The newest descriptor is physically first.
    for index, xid in ((0, 15), (2, 14)):
        cmap = bytearray(BLOCK)
        struct.pack_into("<QQIIII", cmap, 8, 10 + index, xid, 0x4000000c, 0, 1, 1)
        desc = nx.copy()
        struct.pack_into("<Q", desc, 16, xid)
        struct.pack_into("<III", desc, 128, (index + 2) % 4, 0, index)
        desc[984] = 3
        blocks.extend([checksum(cmap), checksum(desc)])
    return blocks, blob


class SealTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "test.raw"
        self.blocks, self.blob = fixture()
        self.ident = ident = str(uuid.UUID(bytes=bytes(self.blocks[3][240:256]))).upper()
        self.profile = {"verification": {"SystemOS": {"sectors": 112, "volume_uuid": ident},
                                        "OS": {"sectors": 179}},
                        "payload": {"adt": {"root_match_volume_uuid": ident}}}

    def inspect(self, cryptex=True):
        image = b"".join(self.blocks)
        if not cryptex:
            image = bytes(34 * 512) + image + bytes(33 * 512)
        self.path.write_bytes(image)
        return inspect_disk(self.path, self.profile, self.blob, cryptex=cryptex)

    def test_sealed_cryptex(self):
        self.assertEqual(self.inspect(), VolumeInfo(self.ident, 12, 0, True, 1201))

    def test_checkpoints_distinguish_container_and_volume_transactions(self):
        def transactions():
            return [(xid, struct.unpack_from("<Q", v, 16)[0])
                    for xid, v in checkpoint_volumes(self.blocks.__getitem__, len(self.blocks) * BLOCK)]

        self.assertEqual(transactions(), [(14, 12), (15, 12)])
        self.blocks[12:] = [bytes(BLOCK)] * 2
        self.assertEqual(transactions(), [(15, 12)])
        self.blocks[10:12] = [bytes(BLOCK)] * 2
        with self.assertRaisesRegex(ValueError, "incomplete"):
            transactions()

    def test_reject_bad_checkpoint_even_if_block_zero_is_valid(self):
        for index, offset, value in ((0, 104, 65), (0, 112, 11), (10, 16, 14), (10, 32, 0),
                                     (10, 36, 102), (11, 88, 1), (11, 136, 3), (12, 8, 10),
                                     (13, 16, 16), (13, 72, 1), (13, 128, 1), (13, 184, 1)):
            self.blocks, self.blob = fixture()
            self.blocks[index][offset] = value
            checksum(self.blocks[index])
            with self.subTest(block=index, offset=offset), self.assertRaises(ValueError):
                self.inspect()

    def test_each_checkpoint_uses_its_own_volume_map(self):
        # Make the older checkpoint reference a different, unsealed copy.
        older = self.blocks[13]
        struct.pack_into("<Q", older, 160, 14)
        checksum(older)
        omap, tree, volume = (block.copy() for block in self.blocks[1:4])
        struct.pack_into("<Q", omap, 48, 15)
        struct.pack_into("<Q", tree, 4048, 16)
        struct.pack_into("<Q", volume, 56, 8)
        struct.pack_into("<QQ", volume, 1024, 0, 0)
        self.blocks.extend(map(checksum, (omap, tree, volume)))
        for index in (0, 11, 13):
            struct.pack_into("<Q", self.blocks[index], 40, len(self.blocks))
            checksum(self.blocks[index])
        self.profile["verification"]["SystemOS"]["sectors"] = len(self.blocks) * 8
        self.assertTrue(self.inspect().sealed)
        volume[240] ^= 1
        checksum(volume)
        with self.assertRaisesRegex(ValueError, "volume identity"):
            self.inspect()

    def test_unsealed_system(self):
        volume = self.blocks[3]
        struct.pack_into("<H", volume, 964, 1)
        struct.pack_into("<Q", volume, 56, 8)
        struct.pack_into("<QQ", volume, 1024, 0, 0)
        checksum(volume)
        self.assertEqual(self.inspect(False), VolumeInfo(self.ident, 12, 0, False, 0))

    def test_check_root_block_and_restore_payload_independently(self):
        self.blocks[9][-1] ^= 1
        with self.assertRaisesRegex(ValueError, "disagree"):
            self.inspect()
        self.blocks[9][-1] ^= 1
        self.blob = self.blob[:16] + bytes(192)
        with self.assertRaisesRegex(ValueError, "disagree"):
            self.inspect()

    def test_bad_checksum_and_inconsistent_metadata(self):
        self.blocks[3][31] ^= 1
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.inspect()
        for index, offset, value in ((3, 216, 1), (3, 56, 8), (4, 8, 5), (4, 16, 13),
                                     (6, 4048, 55), (7, 58, 0),
                                     (7, 34, 2), (8, 36, 1), (8, 44, 20), (8, 48, 1)):
            self.blocks, self.blob = fixture()
            self.blocks[index][offset] = value
            checksum(self.blocks[index])
            with self.subTest(index=index, offset=offset), self.assertRaises(ValueError):
                self.inspect()


class BootFileTests(unittest.TestCase):
    def test_type4_resource(self):
        chunks = [b"a" * 65536, b"last piece"]
        packed = [zlib.compress(c) + b"padding" for c in chunks]
        table = struct.pack("<5I", 2, 20, len(packed[0]), 20 + len(packed[0]), len(packed[1]))
        body = table + b"".join(packed)
        raw = bytearray(256)
        struct.pack_into(">4I", raw, 0, 256, 260 + len(body), 4 + len(body), 50)
        raw.extend(struct.pack(">I", len(body)) + body + bytes(50))
        expected = b"".join(chunks)
        self.assertEqual(inflate_resource(raw, len(expected)), expected)
        for at in (3, 7, 11, 15, 259, 260, 264, 268, 272, 276, 280):
            bad = raw.copy()
            bad[at] ^= 1
            with self.subTest(at=at), self.assertRaises((ValueError, zlib.error)):
                inflate_resource(bad, len(expected))
        for size in (0, 65536, len(expected) - 1, 1 << 22):
            with self.subTest(size=size), self.assertRaises(ValueError):
                inflate_resource(raw, size)

    def test_file_tree_visits_both_sides_of_a_split_object(self):
        def node(branch, ids):
            data = bytearray(BLOCK)
            struct.pack_into("<IIHHIHH", data, 24, 2 if branch else 3, 14,
                             1 if branch else 2, int(branch), len(ids), 0, 16)
            for i, (oid, value) in enumerate(ids):
                struct.pack_into("<4H", data, 56 + i * 8, i * 8, 8, 8 + i * 8, 8)
                struct.pack_into("<Q", data, 72 + i * 8, oid | 4 << 60)
                struct.pack_into("<Q", data, BLOCK - (40 if branch else 0) - 8 * (i + 1), value)
            return data

        tree = [node(True, [(1, 1), (4, 2)]), node(False, [(1, 5), (4, 6)]), node(False, [(4, 7)])]
        self.assertEqual([int.from_bytes(v, "little") for _, _, v in records(tree.__getitem__, 0, 4)],
                         [6, 7])
        for offset, mask in ((24, 1), (28, 1), (32, 1), (34, 1), (36, 1), (58, 8), (60, 8)):
            tree[1][offset] ^= mask
            with self.subTest(at=offset), self.assertRaises(ValueError):
                list(records(tree.__getitem__, 0, 4))
            tree[1][offset] ^= mask
