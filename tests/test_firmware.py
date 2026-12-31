from pathlib import Path
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import pack_firmware as pack


class FirmwareTests(unittest.TestCase):
    def test_volume_sizes(self):
        for size, length in ((pack.DISK_SIZE, 513), (pack.NATIVE_SIZE, pack.DISK_SIZE + 23)):
            with self.subTest(size=size):
                payload = bytes(length - 1) + b"x"
                image = pack.fat_volume(payload, b"tree", size)
                self.assertEqual(pack.read_volume(image),
                                 {b"KERNEL     ": payload, b"KERNEL  ADT": b"tree"})
                sectors = struct.unpack_from("<H", image, 19)[0] or struct.unpack_from("<I", image, 32)[0]
                self.assertEqual(sectors * 512, size)
                self.assertTrue(4085 <= sectors // image[13] < 65525)

    def test_reject_broken_fat(self):
        original = pack.fat_volume(b"x" * 513, b"y")
        second = 512 + 32 * 512
        root = second + 32 * 512
        for offsets, value in (((510,), 0), ((13,), 2), ((512+4,), 7),
                               ((512+4, second+4), 2), ((root+32+26,), 3),
                               ((root+32,), 0), ((root+28,), 0)):
            with self.subTest(offsets=offsets):
                image = bytearray(original)
                for offset in offsets:
                    image[offset] = value
                with self.assertRaises(ValueError):
                    pack.read_volume(image)

    def test_reject_wrong_size_or_empty_payload(self):
        for kernel, tree in ((b"", b"adt"), (b"kernel", b""), (bytes(pack.DISK_SIZE), b"adt")):
            with self.assertRaisesRegex(ValueError, "empty or oversized"):
                pack.fat_volume(kernel, tree)
        with self.assertRaisesRegex(ValueError, "unsupported volume"):
            pack.fat_volume(b"x", b"y", pack.FDT - pack.DISK + 512)

    def test_uefi_and_linux_bounds(self):
        for size in (0, -1, pack.FDT - pack.LINUX + 1):
            with self.assertRaisesRegex(ValueError, "FDT"):
                pack.compile_entry(size)
        for data in (b"", bytes(pack.FD_SIZE)):
            with self.assertRaises(ValueError):
                pack.validate_fd(data)

    def test_kernel_abi(self):
        # A synthetic Mach-O exercises the loader constraints without booting.
        image = bytearray(pack.probe_macho())
        with self.assertRaisesRegex(ValueError, "Darwin 22"):
            pack.validate_kernel(image)
        version = b"Darwin Kernel Version 22.6.0: m1721/xnu-8796.141.3/fixture"
        image[512:512+len(version)] = version
        self.assertEqual(pack.validate_kernel(image), pack.VA + 4096)
        for offset, value in ((8, 2), (12, 12), (20, 8), (36, 73), (80, len(image)+1),
                              (92, 1), (112, 0), (116, 67), (376, 3)):
            with self.subTest(offset=offset):
                bad = image.copy()
                struct.pack_into("<I", bad, offset, value)
                with self.assertRaises(ValueError):
                    pack.validate_kernel(bad)

    def test_xnu_marker(self):
        try:
            from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
            from unicorn.arm64_const import UC_ARM64_REG_X20, UC_ARM64_REG_PC
        except ImportError:
            self.skipTest("Unicorn runs in the board workflow")
        source = pack.ROOT / "vendor/xnu-8796/osfmk/arm64/m1721_entry.s"
        code = pack.compile_asm(source, "xnu-marker", "-x", "assembler-with-cpp", "-DBA_VIDEO=40")
        base = 0x90001000 + 1872 * 3240
        for stride in (4320, 4352):
            cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
            cpu.mem_map(0x10000, 8192)
            cpu.mem_write(0x10000, code)
            cpu.mem_map(base & ~4095, 0x15000)
            cpu.mem_write(0x11000 + 40, struct.pack("<6Q", 0x90600000, 1, stride, 1080, 1920, 32))
            cpu.reg_write(UC_ARM64_REG_X20, 0x11000)
            cpu.emu_start(0x10000, 0x10000 + len(code), count=10000)
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_PC), 0x10000 + len(code))
            self.assertEqual(cpu.reg_read(UC_ARM64_REG_X20), 0x11000)
            square = b"\xff" * 72 if stride == 4320 else bytes(72)
            expected = (bytes(2988) + square + bytes(180)) * 24
            self.assertEqual(cpu.mem_read(base, len(expected)), expected)
