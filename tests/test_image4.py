"""Check DarwinBoot's unpersonalized D20AP handoff without an IPSW or USB."""
import hashlib
from pathlib import Path
import plistlib
import struct
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / ".local/ref/UniXNU/scripts")]
from check_board import OS, check_image4, darwin_adt, decode_adt
from pack_firmware import bind_boot_manifest
from unixnu import devicetree as fdt


class Image4Tests(unittest.TestCase):
    def setUp(self):
        props = fdt.typed_properties(OS["adt"]["chosen"])
        props.append(("chip-id", struct.pack("<I", OS["ipsw"]["chip_id"])))
        chosen = fdt.node("chosen", props, [fdt.node("manifest-properties")])
        self.source = fdt.node("device-tree", children=[chosen])
        self.adt = darwin_adt(self.source, fdt)
        self.tree = decode_adt(self.adt)
        self.chosen = self.tree["/device-tree/chosen"]
        self.identity = {"ApBoardID": "0x02", "ApChipID": "0x8015",
                         "ApSecurityDomain": "0x01", "Ap,OSLongVersion": "20.8.392.0.0,0"}

    def test_d20ap_template_and_restore_identity(self):
        stock = {"/device-tree/chosen": dict(self.chosen, **{"board-id": bytes(4)})}
        check_image4(self.tree)
        check_image4(self.tree, stock=stock, identity=self.identity)
        stock["/device-tree/chosen"]["boot-type"] = b"local\0"
        with self.assertRaisesRegex(ValueError, "boot-type"):
            check_image4(self.tree, stock=stock)
        for field in self.identity:
            wrong = dict(self.identity, **{field: "0x03"})
            with self.subTest(field=field), self.assertRaises(ValueError):
                check_image4(self.tree, identity=wrong)

    def test_missing_or_truncated_input(self):
        for key in ("crypto-hash-method", "boot-type", "mix-n-match-prevention-status",
                    "security-domain", "board-id", "love", "effective-security-mode-ap"):
            original = self.chosen.pop(key)
            with self.subTest(missing=key), self.assertRaises(ValueError):
                check_image4(self.tree)
            self.chosen[key] = original[:-1]
            with self.subTest(short=key), self.assertRaises(ValueError):
                check_image4(self.tree)
            self.chosen[key] = original

    def test_fresh_local_nonce_on_each_generation(self):
        other = decode_adt(darwin_adt(self.source, fdt))
        self.assertNotEqual(self.chosen["boot-nonce"], other["/device-tree/chosen"]["boot-nonce"])
        self.assertEqual(darwin_adt(self.adt, fdt), self.adt)
        self.assertEqual(self.tree["/device-tree/chosen/manifest-properties"]["BNCH"],
                         hashlib.sha384(self.chosen["boot-nonce"]).digest())
        self.chosen["boot-nonce"] = other["/device-tree/chosen"]["boot-nonce"]
        with self.assertRaisesRegex(ValueError, "BNCH"):
            check_image4(self.tree)

    def test_manifest_tracks_images_across_fresh_nonces(self):
        bound = bind_boot_manifest(self.adt, fdt, b"uefi", b"kernel")
        actual = decode_adt(bound)
        check_image4(actual)
        chosen = actual["/device-tree/chosen"]
        raw = chosen["m1721-boot-manifest"]
        self.assertEqual(chosen["boot-manifest-hash"], hashlib.sha384(raw).digest())
        self.assertEqual(plistlib.loads(raw)["sha256"]["KERNEL"], hashlib.sha256(b"kernel").digest())
        self.assertEqual(chosen["boot-nonce"], self.chosen["boot-nonce"])
        self.assertEqual(bind_boot_manifest(bound, fdt, b"uefi", b"kernel"), bound)
        next_adt = darwin_adt(self.source, fdt)
        next_bound = bind_boot_manifest(next_adt, fdt, b"uefi", b"kernel")
        self.assertNotEqual(next_bound, bound)
        self.assertEqual(decode_adt(next_bound)["/device-tree/chosen"]["m1721-boot-manifest"], raw)
        for args in ((b"other", b"kernel"), (b"uefi", b"other")):
            with self.subTest(args=args), self.assertRaisesRegex(ValueError, "different payload"):
                bind_boot_manifest(bound, fdt, *args)
        chosen["boot-manifest-hash"] = bytes(48)
        with self.assertRaisesRegex(ValueError, "manifest digest"):
            check_image4(actual)

    def test_no_synthetic_ticket_or_trust(self):
        props = self.tree["/device-tree/chosen/manifest-properties"]
        for fields, key, data in ((self.chosen, "boot-nonce", bytes(8)), (props, "BNCH", bytes(48)),
                                  (self.chosen, "boot-manifest-hash", bytes(48)),
                                  (self.chosen, "system-trusted", struct.pack("<I", 1))):
            original = fields.get(key)
            fields[key] = data
            with self.subTest(key=key), self.assertRaises(ValueError):
                check_image4(self.tree)
            if original is None:
                del fields[key]
            else:
                fields[key] = original
