"""Geometry of a root container, independent of the outer IPSW or GPT."""
from io import BytesIO
import hashlib
from pathlib import Path
import plistlib
import struct
import sys
import unittest
import uuid
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from check_board import OS, check_root_match
from root_volumes import OsDisk, apfs_size, system_uuid, volume_blob


def apfs_blocks():
    nx, omap, tree, volume = (bytearray(4096) for _ in range(4))
    struct.pack_into("<Q", nx, 16, 15)
    struct.pack_into("<4sIQ", nx, 32, b"NXSB", 4096, 4)
    struct.pack_into("<Q", nx, 160, 1)
    struct.pack_into("<Q", nx, 184, 100)
    struct.pack_into("<H", omap, 24, 11)
    struct.pack_into("<Q", omap, 48, 2)
    struct.pack_into("<HHIHH", tree, 32, 7, 0, 1, 0, 16)
    struct.pack_into("<HH", tree, 56, 0, 16)
    struct.pack_into("<QQ", tree, 72, 100, 12)
    struct.pack_into("<IIQ", tree, 4040, 0, 4096, 3)
    struct.pack_into("<QQ", volume, 8, 100, 12)
    volume[32:36] = b"APSB"
    volume[240:256] = uuid.UUID(OS["payload"]["adt"]["root_match_volume_uuid"]).bytes
    struct.pack_into("<H", volume, 964, 1)
    return list(map(bytes, [nx, omap, tree, volume]))


def udif(start=0, stored=4096, kind=1):
    table = bytearray(284)
    struct.pack_into(">4s4xQQQ", table, 0, b"mish", 0, 8, 0)
    struct.pack_into(">I", table, 200, 2)
    struct.pack_into(">I4x4Q", table, 204, kind, start, 8, 0, stored)
    struct.pack_into(">I", table, 244, 0xffffffff)
    payload = plistlib.dumps({"resource-fork": {"blkx": [{"Name": "Apple_APFS", "Data": bytes(table)}]}})
    footer = bytearray(512)
    footer[:4] = b"koly"
    struct.pack_into(">QQ", footer, 216, 4096, len(payload))
    struct.pack_into(">Q", footer, 492, 8)
    return BytesIO(apfs_blocks()[0] + payload + footer)


class VolumeTests(unittest.TestCase):
    def test_only_matching_system_volume_payload(self):
        payload = bytes(range(208))
        header = bytes.fromhex("3081e21604494d34501604697379731601300481d0")
        raw = header + payload
        spec = {"system_volume_sha256": hashlib.sha256(payload).hexdigest()}

        def extract(data, key="OS.dmg", digest=None):
            name = f"Firmware/{key}.root_hash"
            item = {"Info": {"Path": name}, "Digest": digest or hashlib.sha384(data).digest()}
            identity = {"Manifest": {"OS": {"Info": {"Path": "OS.dmg"}}, "SystemVolume": item}}
            with zipfile.ZipFile(BytesIO(), "w") as archive:
                archive.writestr(name, data)
                return volume_blob(archive, identity, spec)

        self.assertEqual(extract(raw), payload)
        for data in (raw[:-1], raw + b"\0", raw.replace(b"isys", b"cssy"), header + bytes(208)):
            with self.subTest(length=len(data)), self.assertRaises(ValueError):
                extract(data)
        with self.assertRaisesRegex(ValueError, "OS disk"):
            extract(raw, "SystemOS.dmg")
        with self.assertRaisesRegex(ValueError, "IM4P"):
            extract(raw, digest=bytes(48))

    def test_system_object_map(self):
        blocks = apfs_blocks()
        self.assertEqual(system_uuid(blocks.__getitem__, 16384),
                         OS["payload"]["adt"]["root_match_volume_uuid"])
        for number, offset, value in ((0, 16, 11), (1, 24, 0), (2, 34, 1), (2, 58, 0),
                                      (2, 72, 99), (2, 4040, 1), (3, 16, 11), (3, 964, 2)):
            invalid = blocks.copy()
            b = bytearray(invalid[number])
            b[offset] = value
            invalid[number] = bytes(b)
            with self.subTest(block=number, field=offset), self.assertRaises(ValueError):
                system_uuid(invalid.__getitem__, 16384)

    def test_root_matching(self):
        def chosen(match):
            return {"root-matching": plistlib.dumps({"IOProviderClass": "IOMedia",
                                                     "IOPropertyMatch": match}) + b"\0"}
        key = OS["payload"]["adt"]["root_match_volume_uuid"]
        valid = chosen({"UUID": key})
        check_root_match(valid)
        for invalid in ({}, {"root-matching": valid["root-matching"][:-1]},
                        chosen({"Content": "Apple_HFS"}), chosen({"UUID": str(uuid.UUID(int=1))})):
            with self.subTest(fields=invalid), self.assertRaises(ValueError):
                check_root_match(invalid)

    def test_udif_bounds(self):
        disk = OsDisk(udif())
        self.assertEqual(disk.block(0), apfs_blocks()[0])
        for index in (-1, 1):
            with self.assertRaises(ValueError):
                disk.block(index)
        for source in (udif(start=1), udif(stored=4097), udif(stored=0), udif(kind=3)):
            with self.assertRaises(ValueError):
                OsDisk(source)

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
