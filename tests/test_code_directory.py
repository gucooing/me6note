"""Synthetic v2 trust cache, ARM64 load commands and ordinary SHA-256 code slots."""
import hashlib
from pathlib import Path
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from check_dyld import PAGE, verify_pages
from code_directory import check_code_slots, check_macho, parse_trust_hashes


def signed_fixture(data, shift):
    page = 1 << shift
    slots = b"".join(hashlib.sha256(data[i:i+page]).digest() for i in range(0, len(data), page))
    cd = bytearray(96)
    struct.pack_into(">9I4B", cd, 0, 0xfade0c02, 96 + len(slots), 0x20400, 2, 96, 88,
                     0, len(slots) // 32, len(data), 32, 2, 0, shift)
    cd[88:92] = b"unit"
    cd.extend(slots)
    sig = struct.pack(">5I", 0xfade0cc0, len(cd) + 20, 1, 0, 20) + cd
    return sig, slots, {hashlib.sha256(cd).digest()[:20]}


class CodeDirectoryTests(unittest.TestCase):
    def test_v2_order_type_and_count(self):
        header = struct.pack("<I16sI", 2, b"Test", 2)
        older = b"A" * 20 + bytes((1, 0, 1, 0))
        entry = b"B" * 20 + bytes((2, 0, 2, 0))
        self.assertEqual(parse_trust_hashes(header + older + entry), {b"B" * 20})
        for bad in (b"", header + older, header + entry + entry, header + entry + older,
                    header + older + entry[:-1] + b"\1"):
            with self.assertRaises(ValueError):
                parse_trust_hashes(bad)

    def test_four_k_partial_slot(self):
        image = bytearray(4096 + 16)
        struct.pack_into("<I", image, 0, 0xfeedfacf)
        struct.pack_into("<II", image, 16, 2, 16 + 72)
        struct.pack_into("<4I", image, 32, 29, 16, len(image), 20 + 96 + 64)
        struct.pack_into("<II16s4Q4I", image, 48, 25, 72, b"__TEXT", 0x100000000,
                         PAGE, 0, 4096, 5, 5, 0, 0)
        sig, _, trust = signed_fixture(image, 12)
        image.extend(sig)
        self.assertEqual(check_macho(image, trust), 2)
        for i in (0, 16, 20, 32, 36, 40, 44, 4000, 4111, 4112, -1):
            bad = image.copy()
            bad[i] ^= 1
            with self.subTest(at=i), self.assertRaises(ValueError):
                check_macho(bad, trust)
        for off in (72, 80, 88):
            bad = image.copy()
            bad[off + 1] |= 0x10
            with self.subTest(at=off), self.assertRaisesRegex(ValueError, "mapping"):
                check_macho(bad, trust)

    def test_cache_directory_and_sealed_pages_are_independent(self):
        data = bytearray(PAGE)
        struct.pack_into("<QQ", data, 40, PAGE, PAGE)
        sig, slots, trust = signed_fixture(data, 14)
        signature = sig.ljust(PAGE, b"\0")

        def check(body, cache):
            pages = [body, signature]
            expected = ((i * PAGE, hashlib.sha256(p).digest()) for i, p in enumerate(pages))
            return verify_pages(pages, expected, PAGE * 2, cache)

        self.assertEqual(check(data, trust), (data, 1))
        with self.assertRaisesRegex(ValueError, "CDHash"):
            check(data, set())
        for at in range(0, PAGE, 4096):
            bad = data.copy()
            bad[at] ^= 1
            with self.subTest(at=at), self.assertRaisesRegex(ValueError, "slot mismatch"):
                check(bad, trust)
        for at in (0, 4, 8, 12, 16, 20, 24, 36, 48, 52, 59, 64):
            bad = bytearray(sig)
            bad[at] ^= 1
            with self.subTest(at=at), self.assertRaises(ValueError):
                check_code_slots(bad, PAGE, 14, slots, trust)
        with self.assertRaises(ValueError):
            check_code_slots(sig, PAGE, 12, slots, trust)
