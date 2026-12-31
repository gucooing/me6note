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
        with self.assertRaisesRegex(ValueError, "symbol table"):
            pack.validate_kernel(image)

    def test_native_startup(self):
        # Three adjacent segments plus the entry and defined Mach-O symbols.
        image = bytearray(0xc100)
        pc = pack.VA + 0x8000
        thread = 32 + 3 * 72
        symtab = thread + 288
        struct.pack_into("<8I", image, 0, 0xfeedfacf, 0x100000c, 0, 2, 5, symtab + 24 - 32, 1, 0)
        for i, name in enumerate((b"__TEXT", b"__DATA_CONST", b"__TEXT_EXEC")):
            off = i * 0x4000
            prot = 5 if i == 2 else 1
            struct.pack_into("<II16s4Q4I", image, 32 + 72*i, 0x19, 72, name, pack.VA + off,
                             0x4000, off, 0x4000, prot, prot, 0, 0)
        struct.pack_into("<4I", image, thread, 5, 288, 6, 68)
        struct.pack_into("<Q", image, thread+272, pc)
        strings = b"\0__start\0_start_first_cpu\0_arm_init\0"
        struct.pack_into("<6I", image, symtab, 2, 24, 0xc000, 3, 0xc040, len(strings))
        for i, name in enumerate((b"__start", b"_start_first_cpu", b"_arm_init")):
            struct.pack_into("<IBBHQ", image, 0xc000 + i*16, strings.index(name), 0x0f, 1, 0, pc+i*4)
        image[0xc040:0xc040+len(strings)] = strings
        version = b"Darwin Kernel Version 22.6.0: m1721/xnu-8796.141.3/fixture"
        image[1024:1024+len(version)] = version
        struct.pack_into("<I", image, 0x8000, 0x14000001)
        self.assertEqual(pack.validate_kernel(image), pc)
        for offset, value in ((8, 2), (12, 12), (20, 8), (36, 73), (80, len(image)+1),
                              (32+144+60, 1), (thread+8, 0), (thread+12, 67), (thread+272, 3),
                              (symtab+12, 100), (0xc010, 0), (0x8000, 0x14000002), (0x8000, 0)):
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
