"""Offline packer for an m1721 EFI test volume, without ESP, XNU or a root volume."""
import argparse
import gzip
import hashlib
from pathlib import Path
import struct
import subprocess
import sys
import tomllib
import tempfile
import shutil

from check_board import ROOT, BOARD, boot_dtb, check_android, require
from stage_firmware import BASE, SRC, check_layout

FD = tomllib.loads((SRC / "m1721.toml").read_text(encoding="utf8"))["uefi_fd"]
ENTRY = 0x40080000
FDT = 0x43400000


def validate_fd(data):
    require(len(data) == FD["size"], "unexpected FD length")
    size, sig, _, hlen = struct.unpack_from("<Q4sIH", data, 32)
    require(sig == b"_FVH" and size == len(data), "unexpected firmware volume")
    require(56 <= hlen < 4096 and hlen % 2 == 0, "bad FV header length")
    require(sum(struct.unpack_from(f"<{hlen // 2}H", data)) & 0xffff == 0, "invalid FV header checksum")
    require(data[:16] != bytes(16), "missing ARM64 entry instruction")


def compile_entry():
    out = ROOT / "out"
    out.mkdir(exist_ok=True)
    obj, binary = out / "entry.o", out / "entry.bin"
    subprocess.run(["zig", "cc", "-target", "aarch64-freestanding-none",
                    f"-DFD_BASE={FD['base']:#x}", f"-DFD_SIZE={FD['size']:#x}",
                    "-c", SRC / "entry.S", "-o", obj], check=True)
    subprocess.run(["zig", "objcopy", "-O", "binary", "-j", ".text", obj, binary], check=True)
    code = binary.read_bytes()
    require(struct.unpack_from("<QQQ", code, 8) == (0x80000, len(code) + FD["size"], 10),
            "bad ARM64 header")
    require(code[56:60] == b"ARM\x64" and len(code) % 16 == 0, "bad shim alignment")
    return code


def simulate(code, data):
    from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_PROT_READ, UC_PROT_EXEC
    from unicorn.arm64_const import UC_ARM64_REG_X0, UC_ARM64_REG_PC
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    target = FD["base"]
    total = len(code) + len(data)
    require(len(data) == FD["size"] and ENTRY + total < FDT, "unexpected image layout")
    cpu.mem_map(ENTRY, (total + 4095) & ~4095, UC_PROT_READ | UC_PROT_EXEC)
    cpu.mem_write(ENTRY, code + data)
    cpu.mem_map(target, len(data))
    cpu.reg_write(UC_ARM64_REG_X0, FDT)
    # Stop *before* executing any loaded firmware.
    cpu.emu_start(ENTRY, target, timeout=8000000, count=5000000)
    require(cpu.reg_read(UC_ARM64_REG_PC) == target, "SEC entry not reached")
    require(cpu.reg_read(UC_ARM64_REG_X0) == FDT, "FDT address clobbered")
    require(cpu.mem_read(target, len(data)) == data, "firmware did not relocate intact")
    print("OK  ARM64 entry reached FD base with x0 preserved and a byte-exact 3 MiB copy")


def pack(raw, code, data, hardware):
    sys.path.insert(0, str(BASE / "scripts"))
    from unixnu import devicetree as fdt, bootimg
    check_layout()
    validate_fd(data)
    actual = boot_dtb(raw)
    # This RAM-only first-light image has no Android ramdisk. Remove the stale
    # Linux initrd range from the stock DTB so UniXNURamDiskDxe returns cleanly.
    # The vendor DTB has an Android-version quirk that makes fdtput reject the
    # tree, so round-trip through dtc's DTS text form instead.
    dtc = shutil.which("dtc") or str(ROOT / ".local/tools/ucrt64/bin/dtc.exe")
    with tempfile.TemporaryDirectory(dir=ROOT / "out") as tmp:
        source = Path(tmp) / "handoff.dtb"
        text = Path(tmp) / "handoff.dts"
        clean = Path(tmp) / "handoff-clean.dts"
        output = Path(tmp) / "handoff-clean.dtb"
        source.write_bytes(actual)
        subprocess.run([dtc, "-q", "-I", "dtb", "-O", "dts", "-o", text, source], check=True)
        clean.write_text("\n".join(line for line in text.read_text(encoding="utf8").splitlines()
                                      if "linux,initrd-start" not in line and "linux,initrd-end" not in line) + "\n",
                         encoding="utf8")
        subprocess.run([dtc, "-q", "-I", "dts", "-O", "dtb", "-o", output, clean], check=True)
        actual = output.read_bytes()
    check_android(fdt.read_fdt(hardware), fdt.read_fdt(actual), fdt, live=False)
    image = BOARD["bootimg"]["image"]
    page = image["pagesize"]
    payload = code + data
    kernel = gzip.compress(payload, compresslevel=6, mtime=0) + actual
    # The v0 mkbootimg id covers each component followed by its LE length.
    ident = hashlib.sha1(kernel + struct.pack("<III", len(kernel), 0, 0)).digest()
    header = bytearray(raw[:page])
    struct.pack_into("<I", header, 8, len(kernel))
    struct.pack_into("<IIII", header, 16, 0, 0, 0, 0)
    header[576:608] = ident.ljust(32, b"\0")
    require(not header[608:].strip(b"\0"), "unexpected extra header data")
    candidate = bytes(header) + kernel + bytes(-len(kernel) % page)
    require(len(candidate) <= BOARD["m1721"]["boot_bytes"], "image overflow")
    from tempfile import TemporaryDirectory
    with TemporaryDirectory(dir=ROOT / "out") as tmp:
        path, blank = Path(tmp) / "control.img", Path(tmp) / "empty"
        path.write_bytes(candidate)
        blank.write_bytes(b"")
        bootimg.verify(path, payload, actual, blank, image)
    return candidate


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--fd", type=Path)
    cli.add_argument("--sha256", help="expected digest from the selected firmware build")
    cli.add_argument("--boot", type=Path)
    args = cli.parse_args()
    shim = compile_entry()
    if not (args.fd or args.boot or args.sha256):
        simulate(shim, bytes(range(256)) * (FD["size"] // 256))
    else:
        require(args.fd and args.boot and args.sha256, "need --fd, --sha256 and --boot")
        fd = args.fd.read_bytes()
        require(hashlib.sha256(fd).hexdigest() == args.sha256.lower(), "unexpected FD checksum")
        simulate(shim, fd)
        result = pack(args.boot.read_bytes(), shim, fd, (ROOT / "out/m1721.dtb").read_bytes())
        out = ROOT / "out/m1721-uefi-ram.img"
        out.write_bytes(result)
        print(out, len(result), hashlib.sha256(result).hexdigest())
