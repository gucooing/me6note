"""Host checks for target-specific relocations. No phone or IPSW is needed."""
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from build_storage import INHERITED, METHODS, OWN, PURE, SLIDE, imports
from storage_prelink import PRELINK, compact


@unittest.skipUnless((PRELINK / "native_prelink.py").is_file(), "run verify_port.py --fetch")
class StorageLinkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(PRELINK))
        from native_prelink import macho
        cls.macho = staticmethod(macho)

    def test_transport_imports(self):
        self.assertEqual((METHODS, len(PURE), len(OWN), len(INHERITED)), (190, 14, 22, 6))
        # Use real external ARM64 unsigned relocations. No executable code or
        # original Apple symbols other than class names enter this fixture.
        def method(i):
            if i in OWN:
                return f"__ZN10M1721Block_slot_{i}"
            if i in INHERITED:
                return f"__ZN20IOBlockStorageDevice_slot_{i}"
            return f"__ZN9IOService_slot_{i}"

        with tempfile.TemporaryDirectory() as d:
            obj = Path(d) / "table.o"
            src = Path(d) / "table.S"
            src.write_text(".data\n.globl __ZTV10M1721Block\n__ZTV10M1721Block:\n.quad 0,0\n"
                           + "".join(f".quad {method(i)}\n" for i in range(METHODS)))
            subprocess.run(["zig", "cc", "-target", "aarch64-ios", "-c", src, "-o", obj], check=True)
            data = obj.read_bytes()
        image = self.macho(data)
        self.assertEqual(imports(data, image), {method(i): p + SLIDE for i, p in INHERITED.items()})
        bad = data.replace(method(184).encode(), method(184).replace("M1721Block", "BadTransport"[:10]).encode())
        with self.assertRaisesRegex(ValueError, "override at 184"):
            imports(bad, image)
        bad = data.replace(method(21).encode(), method(21).replace("IOBlock", "Unknown").encode())
        with self.assertRaisesRegex(ValueError, "storage import at 21"):
            imports(bad, image)

    def test_compaction_preserves_vm_contents(self):
        names = [b"__PRELINK_TEXT", b"__PLK_TEXT_EXEC", b"__PLK_DATA_CONST",
                 b"__PRELINK_DATA", b"__PRELINK_INFO"]
        data = bytearray(4096 + 8192 * len(names))
        struct.pack_into("<8I", data, 0, 0xfeedfacf, 0x100000c, 0, 2, 5, 5 * 152, 1, 0)
        for i, name in enumerate(names):
            pos = 32 + 152 * i
            va = 0x180000 + i * 8192
            start = 4096 + i * 8192
            struct.pack_into("<II16s4Q4I", data, pos, 25, 152, name, va, 8192, start, 8192, 1, 1, 1, 0)
            struct.pack_into("<16s16sQQI", data, pos + 72, b"section", name, va, 8192, start)
            data[start] = i + 1
        small = compact(data, self.macho)
        self.assertEqual(len(small), len(data) - 3 * 4096)
        for i, seg in enumerate(self.macho(small)["segments"]):
            self.assertEqual((seg["va"], seg["size"]), (0x180000 + i * 8192, 8192))
            self.assertEqual(small[seg["fileoff"]], i + 1)
        data[4096 + 2 * 8192 - 1] = 255
        self.assertEqual(len(compact(data, self.macho)), len(data) - 2 * 4096)
        with self.assertRaisesRegex(ValueError, "trailing"):
            compact(data + b"x", self.macho)
