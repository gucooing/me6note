"""The phone helper, ADT writer and native disk driver share one sector layout."""
import hashlib
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from check_board import OS
from disk_maps import (PART_SECTORS, check_disk_properties, disk_properties, parse_fiemap)
from read_console import extract_log, reset_info

VALID = """OS.raw 0 800 8
OS.raw 8 808 232
OS.raw 240 80 27
SystemOS.raw 0 8 64
OK"""


class DiskMapTests(unittest.TestCase):
    def test_reset_info_keeps_primary_pmic_only(self):
        on = "PMIC@SID0 Power-on reason: Triggered from Hard Reset and 'cold' boot"
        off = "PMIC@SID0: Power-off reason: Triggered from KPDPWR_N (Long Power Key hold)"
        msg = f"[0.28] pm: {on}\n[0.28] pm: {off}\nPMIC@SID2: Power-off reason: PS_HOLD"
        self.assertEqual(reset_info(msg), on + "\n" + off)
        self.assertEqual(reset_info("unrelated logs\nPMIC@SID2 Power-on reason: PON1"), "")

    def test_read_only_current_xnu_console(self):
        region = struct.pack("<3I", 0x9ff77000, 0x80000, 0x1234)
        log = "m1721: XNU ramoops 00001234 online\nrootvp error\nMACH Reboot"
        text = "Android output\nm1721: XNU ramoops deadbeef online\n" + log + "\nother text"
        self.assertEqual(extract_log(text, region), log)
        self.assertEqual(extract_log(log[:-1], region), log[:-1])
        partial = log.split("\n")[0]
        other = "m1721: XNU ramoops 22222222 online\npanic\nMACH Reboot"
        self.assertEqual(extract_log(partial + "\n" + other, region), partial)
        for bad in (b"", region[:8], bytes(12), region[:8] + bytes(4)):
            with self.subTest(region=bad), self.assertRaises(ValueError):
                extract_log(text, bad)

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.specs = {}
        for name, size in (("OS", 267), ("SystemOS", 64)):
            content = bytes(i % 251 for i in range(size * 512))
            (self.folder / (name + ".raw")).write_bytes(content)
            table = b"".join(hashlib.sha256(content[i:i+131072]).digest()
                             for i in range(0, len(content), 131072))
            self.specs[name] = dict(sectors=size, sha256=hashlib.sha256(content).hexdigest(),
                                    table_sha256=hashlib.sha256(table).hexdigest())

    def properties(self):
        return disk_properties(parse_fiemap(VALID, self.specs), self.specs, self.folder)

    def test_merge_and_readback(self):
        props = self.properties()
        maps = check_disk_properties(props, self.specs)
        self.assertEqual(maps["OS"], [(0, 800, 240), (240, 80, 27)])
        self.assertEqual(maps["SystemOS"], [(0, 8, 64)])
        self.assertIsNone(check_disk_properties({}, self.specs))

    def test_reject_overlap_hole_truncation_and_outside_userdata(self):
        for a, b in (("OK", ""), ("8 808", "16 808"), ("0 8 64", "0 800 64"),
                     ("240 80", "240 81"), ("240 80", f"240 {PART_SECTORS - 7}"),
                     ("240 80 27", "240 80 26"), ("0 800", "0 0"), ("OS.raw", "other.raw")):
            with self.subTest(rule=(a, b)), self.assertRaises(ValueError):
                parse_fiemap(VALID.replace(a, b), self.specs)

    def test_reject_mangled_property(self):
        props = self.properties()
        key = "m1721-os-map"
        with self.assertRaises(ValueError):
            check_disk_properties({key: props[key]}, self.specs)
        for i in (0, 4, 8, 12, 16, 20, 24, -1):
            data = bytearray(props[key])
            data[i] ^= 1
            with self.subTest(offset=i), self.assertRaises(ValueError):
                check_disk_properties({**props, key: data}, self.specs)

    def test_native_reader(self):
        image = self.folder / "test.map"
        image.write_bytes(self.properties()["m1721-os-map"])
        exe = self.folder / ("decoder.exe" if sys.platform == "win32" else "decoder")
        cc = ["cc"] if shutil.which("cc") else ["zig", "cc"]
        subprocess.run([*cc, "-std=c11", "-Wall", "-Wextra", "-Werror", ROOT / "tests/disk_map.c",
                        "-o", exe], check=True)
        subprocess.run([exe, image], check=True)

    def test_build_specific_digests(self):
        device = ROOT / "vendor/xnu-8796/bsd/dev"
        source = (device / "m1721_disk.c").read_text().replace('"\n\t    "', '')
        for name in ("OS", "SystemOS"):
            digest = OS["verification"][name]["table_sha256"]
            self.assertIn("".join(f"\\x{b:02x}" for b in bytes.fromhex(digest)), source)
