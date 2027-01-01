"""Package a private m1721 RAM boot. No USB or device writes."""
import argparse
import gzip
import hashlib
import lzma
from pathlib import Path
import plistlib
import re
import struct
import subprocess
import sys
import tempfile
import uuid

from check_board import (ROOT, BOARD, OS, DARWIN_POOL, DARWIN_SIZE, boot_dtb, check_android, check_handoff, check_image4,
                         decode_adt, encode_adt, require)
from stage_firmware import BASE, SRC, check_layout, check_modules
from handoff import KEY as LINUX_KEY

OUT = ROOT / "out"
ENTRY, DISK, LINUX, FDT = 0x40080000, 0x40480000, 0x40880000, 0x43400000
FD_BASE, FD_SIZE = 0x9c000000, 0x300000
DISK_SIZE = LINUX - DISK
NATIVE_SIZE = 46 << 20
assert DISK + NATIVE_SIZE <= FDT
RETURN = ENTRY + 0x400
KEY = b"androidboot.m6uefi="
BLANK = b"-".join([b"00000000"] * 6)
VA = 0xfffffff007004000
PROBE_OFFSET = 4096
SUCCESS = 0x6d172101


def check_fd_memory(data):
    # Several DXE drivers statically link MemoryMapLib. Every copy must
    # agree with SEC and the ADT before we let this FD reach AllocateWindow.
    name = b"Darwin Memory".ljust(32, b"\0")
    require(0 < data.count(name) == data.count(name + struct.pack("<QQ", *DARWIN_POOL)),
            "FD Darwin memory pool mismatch")


def validate_fd(data, *, native=False):
    require(len(data) == FD_SIZE, "unexpected FD length")
    size, sig, _, hlen = struct.unpack_from("<Q4sIH", data, 32)
    require(sig == b"_FVH" and size == len(data), "unexpected firmware volume")
    require(56 <= hlen < 4096 and hlen % 2 == 0, "bad FV header length")
    require(sum(struct.unpack_from(f"<{hlen // 2}H", data)) & 0xffff == 0, "invalid FV header checksum")
    require(data[:16] != bytes(16), "missing ARM64 entry instruction")
    # A matching digest alone does not distinguish a menu-only FD. Inspect the
    # LZMA-guided section that actually contains the dispatched drivers.
    guid = uuid.UUID("EE4E5898-3914-4259-9D6E-DC7BD79403CF").bytes_le
    matches = [m.start() for m in re.finditer(re.escape(guid + b"\x18\0\x01\0"), data)
               if m.start() >= 4 and data[m.start()-1] == 2]
    require(len(matches) == 1, "missing or ambiguous compressed firmware volume")
    off = matches[0]
    end = off - 4 + int.from_bytes(data[off-4:off-1], "little")
    require(off + 33 < end <= len(data), "bad compressed volume length")
    stream = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE, memlimit=64 << 20)
    volume = stream.decompress(data[off+20:end], max_length=16 << 20)
    require(stream.eof and b"_FVH" in volume, "invalid inner volume")
    check_fd_memory(data)
    check_fd_memory(volume)
    for item in (b"M6RETURN", b"M1721FAT", b"DarwinBoot", b"DiskIoDxe", b"Fat"):
        require(item in volume, f"FD lacks m1721 RAM boot support: {item!r}")
    if native:
        require(b"M6NATIVE" in volume, "FD lacks native XNU volume support")
    require(b"BdsDxe.pdb" not in volume, "unexpected competing BDS driver")


def compile_asm(source, name, *defines):
    OUT.mkdir(exist_ok=True)
    obj, binary = OUT / (name + ".o"), OUT / (name + ".bin")
    subprocess.run(["zig", "cc", "-target", "aarch64-freestanding-none", *defines,
                    "-c", source, "-o", obj], check=True)
    subprocess.run(["zig", "objcopy", "-O", "binary", "-j", ".text", obj, binary], check=True)
    return binary.read_bytes()


def compile_entry(span=None):
    if span is None:
        name, marker = "native-entry", b"M6NATIVE"
        flag, end = f"-DNATIVE_DISK_SIZE={NATIVE_SIZE:#x}", DISK + NATIVE_SIZE
    else:
        require(0 < span <= FDT - LINUX, "Android footprint overlaps the FDT")
        name, marker = "entry", b"M6RETURN"
        flag, end = f"-DLINUX_SPAN={span:#x}", LINUX + span
    code = compile_asm(SRC / "entry.S", name, f"-DFD_BASE={FD_BASE:#x}",
                       f"-DFD_SIZE={FD_SIZE:#x}", flag)
    require(struct.unpack_from("<QQQ", code, 8) == (0x80000, end - ENTRY, 10),
            "bad ARM64 header")
    require(len(code) == 4096 and code[56:60] == b"ARM\x64" and code[0x3f8:0x400] == marker
            and (KEY + BLANK in code) == (span is not None), "invalid shim or return address")
    return code


def probe_macho():
    # A single ARM64 __TEXT and LC_UNIXTHREAD, using the same entry convention
    # as XNU. No bootloader API is called once DarwinBoot branches to this code.
    body = compile_asm(ROOT / "probe/darwin.S", "darwin", f"-DPOOL_START={DARWIN_POOL[0]:#x}",
                       f"-DLAST_START={sum(DARWIN_POOL) - DARWIN_SIZE:#x}", f"-DWINDOW_BYTES={DARWIN_SIZE:#x}")
    size = PROBE_OFFSET + len(body)
    require(PROBE_OFFSET < size <= 0x4000, "unexpected Mach-O payload size")
    header = struct.pack("<8I", 0xfeedfacf, 0x100000c, 0, 2, 2, 72 + 288, 1, 0)
    segment = struct.pack("<II16sQQQQIIII", 0x19, 72, b"__TEXT", VA, 0x4000, 0, size, 5, 5, 0, 0)
    thread = bytearray(288)
    struct.pack_into("<4I", thread, 0, 5, 288, 6, 68)
    struct.pack_into("<Q", thread, 272, VA + PROBE_OFFSET)
    return (header + segment + thread).ljust(PROBE_OFFSET, b"\0") + body


def check_start(data, symtab, entry, segments, *, storage=False):
    """Match DarwinBoot's entry to the linked startup code, before stripping."""
    require(symtab is not None, "expected the unstripped XNU symbol table")
    syms, count, strings, size = symtab
    require(syms + count * 16 <= len(data) and strings + size <= len(data),
            "truncated XNU symbol table")
    common = {b"__start", b"_start_first_cpu", b"_arm_init"}
    standalone = {b"_source_corecrypto14_bootstrap", b"_corecrypto_kext_start"}
    prelinked = {b"_m1721_require_crypto", b"_m1721_require_default_post", b"_m1721_image_read"}
    wanted = common | standalone | prelinked
    limit = max(map(len, wanted)) + 1
    found = {}
    for i in range(count):
        idx, kind, section, _, value = struct.unpack_from("<IBBHQ", data, syms + i * 16)
        if kind & 0xee != 0x0e or not section or idx >= size:  # N_SECT, not STAB
            continue
        at = strings + idx
        end = data.find(b"\0", at, min(at + limit, strings + size))
        if end > at:
            name = bytes(data[at:end])
            if name in wanted:
                found[name] = value
    if storage:
        require(prelinked <= found.keys() and b"_source_corecrypto14_bootstrap" not in found,
                "storage requires only the original corecrypto provider")
    else:
        require(standalone <= found.keys() and b"_m1721_require_default_post" not in found,
                "missing standalone corecrypto startup")
    require(common <= found.keys() and found[b"__start"] == entry,
            "native entry does not match XNU startup symbols")
    # arm_vm_init() asserts these segments are adjacent for a standalone kernel.
    layout = {name: (va, end, backed, prot, off) for va, end, backed, prot, name, off in segments}
    require({b"__TEXT", b"__DATA_CONST", b"__TEXT_EXEC"} <= layout.keys(),
            "missing XNU bootstrap segments")
    text, const, code = (layout[n] for n in (b"__TEXT", b"__DATA_CONST", b"__TEXT_EXEC"))
    require(text[4] == 0 and text[1] == const[0] and const[1] == code[0],
            "invalid XNU bootstrap segment layout")
    require(code[3] & 4 and all(code[0] <= pc <= code[2] - 4 and pc % 4 == 0 for pc in found.values()),
            "XNU startup outside __TEXT_EXEC")
    instruction, = struct.unpack_from("<I", data, code[4] + entry - code[0])
    # AArch64 B immediate uses a signed 26-bit displacement in words.
    delta = ((instruction & 0x1ffffff) - (instruction & 0x2000000)) * 4
    require(instruction >> 26 == 5 and entry + delta == found[b"_start_first_cpu"],
            "__start does not branch to start_first_cpu")
    return found[b"_m1721_require_default_post" if storage else b"_source_corecrypto14_bootstrap"]


def validate_kernel(data, *, storage_input=False, grouped=False):
    """Check the native XNU slice against the DarwinBoot ARM64 loader contract."""
    require(32 <= len(data) <= NATIVE_SIZE, "invalid kernel size")
    magic, cpu, subtype, kind, count, length = struct.unpack_from("<6I", data)
    require((magic, cpu, subtype, kind) == (0xfeedfacf, 0x100000c, 0, 2),
            "expected an ARM64 MH_EXECUTE kernel")
    pos, end, entry = 32, 32 + length, None
    require(end <= len(data) and 0 < count <= length // 8, "invalid load commands")
    segments = []
    symtab = None
    init_entries = None
    for _ in range(count):
        require(pos + 8 <= end, "truncated load command")
        cmd, size = struct.unpack_from("<II", data, pos)
        require(size >= 8 and size % 8 == 0 and pos + size <= end, "bad load command size")
        if cmd == 0x19:
            require(size >= 72 and len(segments) < 64, "invalid LC_SEGMENT_64")
            name, va, span, off, file_size, _, prot, sections = struct.unpack_from("<16s4Q3I", data, pos+8)
            require(sections <= (size-72)//80, "truncated section list")
            if span:
                require(file_size <= span and off + file_size <= len(data) and va + span < 1 << 64,
                        "invalid kernel segment")
                if name.rstrip(b"\0") == b"__BOOTDATA":
                    for i in range(sections):
                        key, seg, addr, length, start = struct.unpack_from("<16s16sQQI", data, pos+72+80*i)
                        if key == b"__init_entry_set":
                            require(init_entries is None and seg == name and off <= start and
                                    start + length <= off + file_size and addr == va + start - off and
                                    length % 24 == 0, "invalid XNU startup table")
                            init_entries = memoryview(data)[start:start+length]
                segments.append((va, va+span, va+file_size, prot, name.rstrip(b"\0"), off))
        elif cmd == 2:
            require(size == 24 and symtab is None, "invalid LC_SYMTAB")
            symtab = struct.unpack_from("<4I", data, pos+8)
        elif cmd == 5:
            require(entry is None and size == 288 and struct.unpack_from("<II", data, pos+8) == (6, 68),
                    "expected one ARM64 LC_UNIXTHREAD")
            entry, = struct.unpack_from("<Q", data, pos+272)
        pos += size
    require(pos == end and segments and entry is not None and entry % 4 == 0, "invalid kernel entry")
    segments.sort()
    require(all(a[1] <= b[0] for a, b in zip(segments, segments[1:])), "overlapping kernel segments")
    if grouped:
        require(b"m1721-vm-page-size\0" in data and all((a | end_va) % 16384 == 0
                for a, end_va, *_ in segments), "need a 16 KiB aligned m1721 VM kernel")
    require(any(a <= entry < backed and prot & 4 for a, _, backed, prot, _, _ in segments),
            "entry outside executable file data")
    base = segments[0][0]
    require(base % 4096 == 0 and base + DARWIN_SIZE < 1 << 64 and
            segments[-1][1] - base <= 220 << 20, "kernel cannot fit the Darwin window")
    require(any(a == VA and name == b"__TEXT" for a, _, _, _, name, _ in segments) and
            b"Darwin Kernel Version 22.6.0" in data and b"m1721/xnu-8796.141.3/" in data,
            "expected m1721 Darwin 22.6.0 XNU 8796.141.3")
    required = {b"__PRELINK_TEXT", b"__PLK_TEXT_EXEC", b"__PLK_DATA_CONST",
                b"__PRELINK_DATA", b"__PRELINK_INFO"}
    extra = required.intersection(s[4] for s in segments)
    require(not extra or (not storage_input and extra == required), "incomplete storage prelink")
    bootstrap = check_start(data, symtab, entry, segments, storage=storage_input or bool(extra))
    # XNU 8796: struct startup_entry, SYSCTL (15) runs before PE_init_iokit.
    require(init_entries is not None, "missing XNU startup table")
    hooks = [(phase, rank, arg) for phase, rank, func, arg in struct.iter_unpack("<IIQQ", init_entries)
             if func == bootstrap]
    require(hooks == [(15, 0xffffffff, 0)], "unexpected corecrypto startup policy at SYSCTL")
    return entry


def geometry(size):
    # FAT16 counts clusters, not sectors. The larger volume needs a 32-bit
    # sector count and two sectors per cluster to remain below 65525 clusters.
    require(size in (DISK_SIZE, NATIVE_SIZE), "unsupported volume size")
    spc = 1 if size == DISK_SIZE else 2
    sectors = size // 512
    return spc, sectors if sectors < 65536 else 0, sectors // (spc * 256), sectors if sectors >= 65536 else 0


def fat_volume(kernel, adt, size=DISK_SIZE):
    """FAT16 superfloppy, two mirrored FATs, fixed 8.3 root entries."""
    spc, sectors, fat_sectors, large = geometry(size)
    image = bytearray(size)
    unit, root_entries = spc * 512, 64
    root = (1 + 2 * fat_sectors) * 512
    start = root + root_entries * 32
    struct.pack_into("<3s8sHBHBHHBHHHII", image, 0, b"\xeb\x3c\x90", b"M1721FAT",
                     512, spc, 1, 2, root_entries, sectors, 0xf8, fat_sectors, 32, 2, 0, large)
    struct.pack_into("<BBBI11s8s", image, 36, 0x80, 0, 0x29, 0x17211607, b"M1721      ", b"FAT16   ")
    image[510:512] = b"\x55\xaa"
    fat = bytearray(fat_sectors * 512)
    struct.pack_into("<HH", fat, 0, 0xfff8, 0xffff)
    cluster = 2
    for n, (name, data) in enumerate(((b"KERNEL     ", kernel), (b"KERNEL  ADT", adt))):
        count = (len(data) + unit - 1) // unit
        pos = start + (cluster - 2) * unit
        require(count and pos + count * unit <= len(image), "empty or oversized FAT payload")
        struct.pack_into("<11sB14xHI", image, root + 32 * n, name, 1, cluster, len(data))
        image[pos:pos+len(data)] = data
        for i in range(cluster, cluster+count):
            struct.pack_into("<H", fat, i*2, 0xffff if i == cluster+count-1 else i+1)
        cluster += count
    image[512:root] = fat * 2
    return bytes(image)


def read_volume(image):
    expected = geometry(len(image))
    require(image[3:11] == b"M1721FAT" and image[510:512] == b"\x55\xaa",
            "invalid volume")
    sector, spc, first, tables, entries, total, media, length = struct.unpack_from("<HBHBHHBH", image, 11)
    large, = struct.unpack_from("<I", image, 32)
    require((sector, first, tables, entries, media) == (512, 1, 2, 64, 0xf8) and
            (spc, total, length, large) == expected, "FAT geometry")
    unit = spc * sector
    root = (first + tables * length) * sector
    fat = image[sector:(length + 1) * sector]
    require(fat == image[(length + 1)*sector:root] and fat[:4] == b"\xf8\xff\xff\xff", "FAT copies")
    start = root + entries * 32
    files, used = {}, set()
    for pos in range(root, start, 32):
        if not image[pos]:
            break
        name, flags, cluster, size = struct.unpack_from("<11sB14xHI", image, pos)
        require(name in (b"KERNEL     ", b"KERNEL  ADT") and name not in files and flags == 1,
                "unexpected FAT entry")
        buf = bytearray()
        while cluster != 0xffff:
            offset = start + (cluster - 2) * unit
            require(cluster >= 2 and cluster not in used and offset + unit <= len(image), "FAT chain")
            used.add(cluster)
            buf.extend(image[offset:offset+unit])
            cluster, = struct.unpack_from("<H", fat, 2 * cluster)
        require(len(buf) - unit < size <= len(buf) and size > 0, "wrong FAT length")
        files[name] = bytes(buf[:size])
    require(len(files) == 2, "missing FAT entry")
    return files


def simulate(code, fd, kernel=None, adt=None):
    """Execute the shim and refusal paths. Never emulate the native kernel."""
    from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_PROT_READ, UC_PROT_EXEC
    from unicorn.arm64_const import (UC_ARM64_REG_X0, UC_ARM64_REG_X1, UC_ARM64_REG_X2,
                                    UC_ARM64_REG_X3, UC_ARM64_REG_PC)
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    cpu.mem_map(ENTRY, 4096 + FD_SIZE, UC_PROT_READ | UC_PROT_EXEC)
    cpu.mem_write(ENTRY, code + fd)
    cpu.mem_map(FD_BASE, FD_SIZE)
    cpu.mem_map(0x0b017000, 4096)
    cpu.mem_map(LINUX, 4096)
    cpu.mem_map(FDT, 4096)
    cpu.reg_write(UC_ARM64_REG_X0, FDT)
    cpu.emu_start(ENTRY, FD_BASE, timeout=8000000, count=5000000)
    require(cpu.reg_read(UC_ARM64_REG_PC) == FD_BASE and cpu.reg_read(UC_ARM64_REG_X0) == FDT,
            "SEC entry or x0 mismatch")
    require(cpu.mem_read(FD_BASE, len(fd)) == fd, "corrupt firmware relocation")

    if kernel is None:
        require(code[0x3f8:0x400] == b"M6NATIVE", "native shim marker")
        scanout = 0x90001000
        cpu.mem_map(scanout, 0x50000)
        for stage in (1, 4):
            cpu.reg_write(UC_ARM64_REG_X0, (stage << 24) | 3)
            cpu.emu_start(RETURN, LINUX, timeout=3000000, count=60000)
            require(RETURN <= cpu.reg_read(UC_ARM64_REG_PC) < ENTRY + 4096, "native error escaped shim")
            pixels = bytearray(3240 * 96)
            for i in range(stage):
                for row in range(i * 24, i * 24 + 16):
                    pixels[row*3240:row*3240+288] = b"\xff\x00\xff" * 96
            require(cpu.mem_read(scanout, len(pixels)) == pixels, "bad native refusal marker")
        print("OK  native FD relocation and bounded error display")
        return

    phys = DARWIN_POOL[0] + (VA & ((32 << 20) - 1))
    pc = struct.unpack_from("<Q", kernel, 32 + 72 + 272)[0] - VA + phys
    cpu.mem_map(phys, 0x8000 + ((len(adt) + 4095) & ~4095))
    cpu.mem_write(phys, kernel)
    cpu.mem_write(phys + 0x8000, adt)
    args = bytearray(0x2e0)
    top = phys + 0x8000 + ((len(adt) + 0x3fff) & ~0x3fff)
    struct.pack_into("<HH4x4Q6Q8xQI", args, 0, 2, 2, VA, phys, DARWIN_SIZE, top,
                     0x90600000, 1, 4320, 1080, 1920, 32, VA + 0x8000, len(adt))
    struct.pack_into("<Q", args, 0x2d8, DARWIN_SIZE)
    for start, arg, status, corrupt in ((pc, phys + 0x4000, SUCCESS, None),
                                        (pc, phys, 0x6d000002, None),
                                        (pc, phys + 0x4000, 0x6d000003, 0x2d8),
                                        (pc, phys + 0x4000, 0x6d000004, 0x60),
                                        (pc, phys + 0x4000, 0x6d000005, 0x38),
                                        (RETURN, 0x04000003, 0x04000003, None)):
        block = bytearray(4096)
        struct.pack_into(">II", block, 0, 0xd00dfeed, len(block))
        block[512:512+len(KEY)+len(BLANK)] = KEY + BLANK
        cpu.mem_write(FDT, bytes(block))
        case = args.copy()
        if corrupt is not None:
            case[corrupt] ^= 1
        cpu.mem_write(phys+0x4000, bytes(case))
        cpu.reg_write(UC_ARM64_REG_X0, arg)
        cpu.emu_start(start, LINUX, timeout=3000000, count=200000)
        regs = [cpu.reg_read(r) for r in (UC_ARM64_REG_PC, UC_ARM64_REG_X0, UC_ARM64_REG_X1,
                                          UC_ARM64_REG_X2, UC_ARM64_REG_X3)]
        require(regs == [LINUX, FDT, 0, 0, 0], "invalid Linux continuation")
        offset = 512 + len(KEY)
        fields = bytes(cpu.mem_read(FDT + offset, len(BLANK)))
        values = [int(part, 16) for part in fields.split(b"-")]
        require(values[0] == status, f"bad result marker: {fields!r}")
        if status == SUCCESS:
            require(values[1:5] == [phys, DARWIN_SIZE, len(adt), 0x90600000], "boot_args mismatch")
        block[offset:offset+len(fields)] = fields
        require(cpu.mem_read(FDT, len(block)) == block, "FDT overrun")
    print("OK  FD relocation, Mach-O boot_args, bad pointer and EFI refusal return to Linux")


def android_id(kernel, ramdisk):
    digest = hashlib.sha1()
    for part in (kernel, ramdisk, b""):
        digest.update(part)
        digest.update(struct.pack("<I", len(part)))
    return digest.digest()


def local_boot_manifest(fd, kernel):
    """Identity of the local DarwinBoot payload set, independent of the nonce and file extents.

    This is an unsigned development manifest. Nothing here attests to Apple
    personalization, and the board must keep its untrusted boot state.
    """
    spec = OS["verification"]
    return plistlib.dumps({
        "format": "m1721-darwinboot-v1",
        "build": OS["ipsw"]["build"],
        "sha256": {
            "UEFI": hashlib.sha256(fd).digest(),
            "KERNEL": hashlib.sha256(kernel).digest(),
            "BuildManifest.plist": bytes.fromhex(spec["manifest_sha256"]),
            "SystemVolume": bytes.fromhex(spec["system_volume_sha256"]),
            "OS": bytes.fromhex(spec["OS"]["sha256"]),
            "SystemOS": bytes.fromhex(spec["SystemOS"]["sha256"]),
        },
    }, fmt=plistlib.FMT_BINARY, sort_keys=True)


def bind_boot_manifest(adt, fdt, fd, kernel):
    nodes = decode_adt(adt)
    check_image4(nodes)
    chosen = nodes["/device-tree/chosen"]
    manifest = local_boot_manifest(fd, kernel)
    if "m1721-boot-manifest" in chosen:
        require(chosen["m1721-boot-manifest"] == manifest, "local manifest describes a different payload")
        return adt
    chosen["m1721-boot-manifest"] = manifest
    chosen["boot-manifest-hash"] = hashlib.sha384(manifest).digest()
    data = encode_adt(nodes, fdt)
    require(decode_adt(data) == nodes, "local manifest ADT round trip failed")
    return data


def build(fd, raw, adt, native=None):
    sys.path.insert(0, str(BASE / "scripts"))
    from unixnu import devicetree as fdt, bootimg
    validate_fd(fd, native=native is not None)
    dtb = boot_dtb(raw)
    hw = fdt.read_fdt((OUT / "m1721.dtb").read_bytes())
    check_android(hw, fdt.read_fdt(dtb), fdt, live=False)
    size, _, rdsize, _, second, _, _, page = struct.unpack_from("<8I", raw, 8)
    rdstart = page + size + (-size % page)
    ramdisk = raw[rdstart:rdstart+rdsize]
    original = raw[page:page+size]
    require(not second and 0 < rdsize <= 0x200000 and not raw[rdstart+rdsize:].strip(b"\0"),
            "unexpected extra component or ramdisk")
    require(raw[576:596] == android_id(original, ramdisk), "stock v0 component ID")
    chosen = decode_adt(adt)["/device-tree/chosen"]
    grouped = "m1721-vm-page-size" in chosen
    if native is not None and "m1721-os-map" in chosen:
        adt = bind_boot_manifest(adt, fdt, fd, native)
    check_handoff(hw, decode_adt(adt), fdt)
    if native is None:
        require(not grouped, "16 KiB VM pages need a native kernel")
        linux = gzip.decompress(original[:-len(dtb)])
        offset, span, flags = struct.unpack_from("<QQQ", linux, 8)
        require(offset == 0x80000 and flags == 10 and len(linux) <= span, "unexpected Linux header")
        code, payload, size = compile_entry(span), probe_macho(), DISK_SIZE
        simulate(code, fd, payload, adt)
    else:
        entry = validate_kernel(native, grouped=grouped)
        print(f"Native XNU entry {entry:#x}, SHA256 {hashlib.sha256(native).hexdigest()}")
        code, payload, size = compile_entry(), native, NATIVE_SIZE
        linux = b""
        simulate(code, fd)
    disk = fat_volume(payload, adt, size)
    require(read_volume(disk) == {b"KERNEL     ": payload, b"KERNEL  ADT": adt}, "FAT payload mismatch")
    combined = (code + fd).ljust(DISK - ENTRY, b"\0") + disk + linux
    require(combined[DISK-ENTRY+size:] == linux and len(combined) <= FDT - ENTRY, "payload placement")
    kernel = gzip.compress(combined, compresslevel=6, mtime=0) + dtb
    header = bytearray(raw[:page])
    cmd = bytes(header[64:576]).rstrip(b"\0")
    require(not header[608:].strip(b"\0") and b"\0" not in cmd and KEY not in cmd
            and LINUX_KEY not in cmd, "unexpected header or existing marker")
    if native is None:
        cmd += b" " + KEY + BLANK
    require(len(cmd) < 512, "command line overflow")
    header[64:576] = cmd.ljust(512, b"\0")
    struct.pack_into("<I", header, 8, len(kernel))
    header[576:608] = android_id(kernel, ramdisk).ljust(32, b"\0")
    image = bytes(header) + kernel + bytes(-len(kernel) % page) + ramdisk + bytes(-len(ramdisk) % page)
    require(len(image) <= len(raw), "image exceeds partition geometry")
    with tempfile.TemporaryDirectory(dir=OUT) as tmp:
        path, rd = Path(tmp) / "test.img", Path(tmp) / "initrd"
        path.write_bytes(image)
        rd.write_bytes(ramdisk)
        bootimg.verify(path, combined, dtb, rd, BOARD["bootimg"]["image"])
    return image


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--check-fd", type=Path, help="validate both firmware boot modes without device files")
    cli.add_argument("--fd", type=Path)
    cli.add_argument("--sha256", help="expected digest of the selected FD")
    cli.add_argument("--boot", type=Path)
    cli.add_argument("--kernel", type=Path, help="m1721 native kernel.macho, replaces the probe and Linux")
    args = cli.parse_args()
    check_layout()
    check_modules()
    if args.check_fd:
        require(not (args.fd or args.boot or args.sha256 or args.kernel), "--check-fd takes no boot inputs")
        validate_fd(args.check_fd.read_bytes(), native=True)
        print("OK  m1721 diagnostic and native firmware")
        return
    adt = (OUT / "m1721-test.adt").read_bytes()
    if not (args.fd or args.boot or args.sha256 or args.kernel):
        probe = probe_macho()
        require(read_volume(fat_volume(probe, adt))[b"KERNEL     "] == probe, "FAT readback")
        dummy = bytes(range(256)) * (FD_SIZE // 256)
        simulate(compile_entry(0x29f6000), dummy, probe, adt)
        simulate(compile_entry(), dummy)
        return
    require(args.fd and args.boot and args.sha256, "need --fd, --sha256 and --boot")
    fd = args.fd.read_bytes()
    require(hashlib.sha256(fd).hexdigest() == args.sha256.lower(), "unexpected FD checksum")
    image = build(fd, args.boot.read_bytes(), adt, args.kernel.read_bytes() if args.kernel else None)
    out = OUT / ("m1721-xnu-ram.img" if args.kernel else "m1721-darwin-ram.img")
    out.write_bytes(image)
    print(out, len(image), hashlib.sha256(image).hexdigest())


if __name__ == "__main__":
    main()
