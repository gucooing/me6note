"""Prepare a RAM-only ARM64 entry measurement using this handset's own Linux Image."""
import argparse
import gzip
import hashlib
from pathlib import Path
import struct
import subprocess
import zlib

from check_board import ROOT, boot_dtb, require

PAD = 2 << 20
KEY = b"androidboot.m6hand="
EMPTY = b"-".join([b"00000000"] * 5)
STRIPE = b" androidboot.m6bar=00000000"


def emulate(wrapper, empty):
    from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_PROT_READ
    from unicorn.arm64_const import (UC_ARM64_REG_PC, UC_ARM64_REG_X0,
                                    UC_ARM64_REG_X1, UC_ARM64_REG_X2, UC_ARM64_REG_X3)
    regs = [UC_ARM64_REG_X0, UC_ARM64_REG_X1, UC_ARM64_REG_X2, UC_ARM64_REG_X3]
    # Feed the real instructions valid, absent, mismatched and truncated markers.
    for base, pointer, value, limit, success in [
        (0x40080000, 0x43400000, empty, 4096, True),
        (0x80080000, 0x83400000, empty, 4096, True),
        (0x40080000, 0x43400000, b"X" + empty[1:], 4096, False),
        (0x40080000, 0x43400000, empty, 520, False),
        (0x40080000, 0x43400000, empty, PAD + 1, False),
        (0x40080000, 0, empty, 0, False),
    ]:
        cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        cpu.mem_map(base, 0x40000)
        cpu.mem_write(base, wrapper)
        cpu.mem_map(base + PAD, 4096)
        extra = []
        if empty != EMPTY and success:
            extra = [0x90001000, (1920 << 16) | 1080, 3240, 0x2243f, 0x20001]
            cpu.mem_map(0x1a15000, 4096, UC_PROT_READ)
            pipe = 0x1a15000
            if base == 0x80080000:
                pipe = 0x1a05000
                cpu.mem_map(pipe, 4096, UC_PROT_READ)
            for off, val in zip([0x14, 0, 0x24, 0x30, 0x34], extra):
                cpu.mem_write(pipe + off, struct.pack("<I", val))
        stripe = success and empty.endswith(STRIPE) and base == 0x40080000
        if stripe:
            cpu.mem_map(0x90001000, 0x26000)
            before = bytes(range(256)) * 608
            cpu.mem_write(0x90001000, before)
        block = bytearray(4096)
        struct.pack_into(">II", block, 0, 0xd00dfeed, limit)
        index = 512 + len(KEY)
        block[512:index + len(value)] = KEY + value
        if pointer:
            cpu.mem_map(pointer, len(block))
            cpu.mem_write(pointer, bytes(block))
        args = [pointer, 1, 2, 3]
        for reg, arg in zip(regs, args):
            cpu.reg_write(reg, arg)
        cpu.emu_start(base, base + PAD, timeout=6000000, count=0 if stripe else 100000)
        require(cpu.reg_read(UC_ARM64_REG_PC) == base + PAD, "wrong continuation")
        require([cpu.reg_read(r) for r in regs] == args, "Linux boot registers changed")
        if not pointer:
            continue
        after = cpu.mem_read(pointer, len(block))
        if success:
            result = bytes(after[index:index + len(value)])
            if stripe:
                require(result.endswith(b"m6bar=00000001"), "stripe readback failed")
                require(cpu.mem_read(0x90001000, len(before)) == before, "failed to restore stripe")
            elif empty.endswith(STRIPE):
                require(result.endswith(STRIPE), "unmatched board must not touch display")
            numbers = [int(i, 16) for i in result.split(b" ")[0].split(b"-")]
            require(numbers[:2] == [base, pointer] and numbers[5:] == extra, "bad measurements")
            block[index:index + len(value)] = result
        require(block == after, "unexpected FDT change")
    print("OK  6 emulated ARM64 handoffs, x0..x3 preserved")


def build(raw, code, display=False, stripe=False):
    empty = EMPTY + b"-" + EMPTY if display else EMPTY
    if stripe:
        empty += STRIPE
    tail = boot_dtb(raw)
    size, _, rsize, _, second, _, _, page = struct.unpack_from("<8I", raw, 8)
    align = lambda n: (n + page - 1) // page * page
    ramstart = page + align(size)
    ramdisk = raw[ramstart:ramstart+rsize]
    compressed = raw[page:page+size]
    require(not second and not raw[ramstart+align(rsize):].strip(b"\0"), "unexpected payload")
    require(not raw[608:page].strip(b"\0"), "extended Android header")

    def image_id(kernel):
        # The v0 format's ordinary mkbootimg component identifier.
        digest = hashlib.sha1()
        for part in (kernel, ramdisk, b""):
            digest.update(part)
            digest.update(struct.pack("<I", len(part)))
        return digest.digest()

    require(raw[576:596] == image_id(compressed), "original v0 component ID mismatch")
    linux = gzip.decompress(compressed[:-len(tail)])
    offset, length, flags = struct.unpack_from("<QQQ", linux, 8)
    require(offset == 0x80000 and flags == 0xa and len(linux) <= length <= 0x3000000,
            "unexpected Image alignment, placement flags or footprint")
    require(code[56:60] == linux[56:60] and len(code) < 4096 and code.endswith(KEY + empty),
            "unexpected wrapper")
    wrapper = bytearray(code)
    struct.pack_into("<QQQ", wrapper, 8, offset, length + PAD, flags)
    emulate(bytes(wrapper), empty)
    kernel = gzip.compress(bytes(wrapper).ljust(PAD, b"\0") + linux, compresslevel=6, mtime=0) + tail
    header = bytearray(raw[:page])
    cmd = bytes(header[64:576]).rstrip(b"\0")
    require(KEY not in cmd and b"\0" not in cmd, "existing measurement or split cmdline")
    cmd += b" " + KEY + empty
    require(len(cmd) < 512, "command line overflow")
    header[64:576] = cmd.ljust(512, b"\0")
    struct.pack_into("<I", header, 8, len(kernel))
    header[576:596] = image_id(kernel)
    probe = bytes(header) + kernel.ljust(align(len(kernel)), b"\0") + ramdisk.ljust(align(rsize), b"\0")
    require(len(probe) <= len(raw), "control image exceeds original partition size")
    require(boot_dtb(probe.ljust(len(raw), b"\0")) == tail, "appended FDT changed")
    require(gzip.decompress(kernel[:-len(tail)])[PAD:] == linux, "Linux Image changed")
    require(probe[page+align(len(kernel)):][:rsize] == ramdisk, "ramdisk changed")
    return probe


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("boot", type=Path)
    parser.add_argument("--display", action="store_true", help="read m1721 MDP5 scanout registers")
    parser.add_argument("--stripe", action="store_true", help="temporarily draw and restore a 48-row test stripe")
    args = parser.parse_args()
    out = ROOT / "out"
    out.mkdir(exist_ok=True)
    obj, binary = out / "handoff.o", out / "handoff.bin"
    defines = ["-DSAMPLE_MDP5"] if args.display or args.stripe else []
    if args.stripe:
        defines.append("-DTEST_STRIPE")
    subprocess.run(["zig", "cc", "-target", "aarch64-freestanding-none", *defines, "-c",
                    ROOT / "probe/handoff.S", "-o", obj], check=True)
    subprocess.run(["zig", "objcopy", "-O", "binary", "-j", ".text", obj, binary], check=True)
    result = build(args.boot.read_bytes(), binary.read_bytes(), args.display or args.stripe, args.stripe)
    name = "m1721-stripe.img" if args.stripe else ("m1721-display.img" if args.display else "m1721-handoff.img")
    (out / name).write_bytes(result)
    print(f"OK  {name}  {len(result)} bytes  {hashlib.sha256(result).hexdigest()}")
