"""Prelink D20AP storage locally. Only accepts a storage-specific XNU input.

Keep the resulting kernelcache on the build host. Passing these checks does
not demonstrate extension startup, media discovery or a mounted filesystem.
"""
import argparse
import hashlib
from pathlib import Path
import struct
import sys
import zipfile

from check_board import ROOT, OS, decode_adt, require, restore_identity
from disk_maps import check_disk_properties
from build_storage import FAMILY, SLIDE
from pack_firmware import NATIVE_SIZE, fat_volume, read_volume, validate_kernel

PRELINK = ROOT / ".local/ref/UniXNU/kits/XnuPrelink"
VOLUME = "com.apple.filesystems.apfs"
ZLIB = "com.apple.AppleFSCompression.AppleFSCompressionTypeZlib"
ZLIB_TEXT_HASH = "2e6575af106a4fab48edf1d1bec7db8e595f239070e4e2112462645d560a06bf"
ARM64_HASH = "ae36144edbd1aebce562b662ed0c19053c95026d0950eeab5c9e695fe72e2f71"


def load_cache(ipsw):
    """The pinned kernelcache is an IM4P with one ordinary ARM64 slice."""
    import lzfse
    with zipfile.ZipFile(ipsw) as z:
        identity = restore_identity(z)
        path = identity["Manifest"]["KernelCache"]["Info"]["Path"]
        data = z.read(path)
        require(data[8:12] == b"IM4P" and data[14:18] == b"krnl", "expected an IM4P kernel")
        cache = lzfse.decompress(data[data.index(b"bvx2"):])
    magic, count, arch, subtype, at, size, align = struct.unpack_from(">7I", cache)
    require((magic, count, arch, subtype, at, align) == (0xcafebabe, 1, 0x100000c, 0, 28, 0)
            and len(cache) == at + size, "unexpected ARM64 slice")
    raw = cache[at:]
    require(hashlib.sha256(raw).hexdigest() == ARM64_HASH, "unexpected D20AP kernelcache")
    return raw


def omit_debug_records(data, macho):
    """Drop only the contiguous local N_STAB suffix in the 8796 linker output.

    This runs on the source-built XNU *before* prelink. Keep the original
    storage-input.macho for debugging. No names, runtime symbols, section
    bytes, VM addresses or relocation entries need to be rewritten.
    """
    image = macho(data)
    le, = [s for s in image["segments"] if s["name"] == "__LINKEDIT"]
    require(not le["sections"] and le["fileoff"] + le["filesize"] == len(data)
            and all(s is le or s["fileoff"] + s["filesize"] <= le["fileoff"]
                    for s in image["segments"]), "expected a final kernel __LINKEDIT")
    commands = image["commands"]
    require(all(cmd in (2, 5, 11, 0x19, 0x1b, 0x26, 0x2a, 0x32) for cmd, _, _ in commands),
            "unexpected kernel link-edit command")
    sym, = [pos for cmd, pos, size in commands if cmd == 2 and size == 24]
    dyn, = [pos for cmd, pos, size in commands if cmd == 11 and size == 80]
    start, total, strings, length = struct.unpack_from("<4I", data, sym + 8)
    fields = list(struct.unpack_from("<18I", data, dyn + 8))
    local, count = fields[1], fields[3]
    indirect, entries = fields[12:14]
    rel, nrel = fields[16:]
    require(fields[:6] == [0, local, local, count, total, 0] and local + count == total
            and not any(fields[6:12] + fields[14:16]), "unexpected kernel symbol partitions")
    require(le["fileoff"] <= start and start + 16 * total == indirect
            and indirect + 4 * entries <= strings and strings + length == len(data)
            and (not nrel or le["fileoff"] <= rel <= start - 8 * nrel),
            "unexpected kernel symbol offsets")
    # Local relocations use section ordinals. Only special indirect symbols
    # are allowed, since a real nlist index would require translation.
    require(all(not (word & (1 << 27)) for _, word in struct.iter_unpack("<II", data[rel:rel + 8 * nrel]))
            and all(index in (0x80000000, 0xc0000000)
                    for index, in struct.iter_unpack("<I", data[indirect:indirect + 4 * entries])),
            "kernel relocations reference symbol indices")
    for cmd, pos, size in commands:
        if cmd == 0x26:
            require(size == 16 and sum(struct.unpack_from("<II", data, pos + 8)) <= start,
                    "unexpected function starts")
    for segment in image["segments"]:
        for section in segment["sections"]:
            require(struct.unpack_from("<I", data, section["command_offset"] + 60)[0] == 0,
                    "unexpected section relocations")
    kinds = data[start + 4:indirect:16]
    first = next((i for i, kind in enumerate(kinds) if kind & 0xe0), local)
    require(first <= local and all(kind & 0xe0 for kind in kinds[first:local])
            and all(not kind & 0xe0 for kind in kinds[local:]), "unexpected N_STAB layout")
    if first == local:
        return data
    removed = (local - first) * 16
    out = bytearray(data[:start + first * 16])
    out.extend(data[start + local * 16:])
    fields[1] = fields[2] = first
    fields[4] = first + count
    fields[12] -= removed
    struct.pack_into("<18I", out, dyn + 8, *fields)
    struct.pack_into("<4I", out, sym + 8, start, first + count, strings - removed, length)
    struct.pack_into("<Q", out, le["command_offset"] + 48, le["filesize"] - removed)
    return bytes(out)


def compact(data, macho):
    """DarwinBoot zeros the window before copying segment.filesize bytes.

    Preserve the native kernel, export table and all virtual extents. Only the
    appended prelink segments move in the file. Drop whole trailing zero pages
    in the three single-section segments. Keep the sparse index in __PRELINK_TEXT.
    """
    names = {"__PRELINK_TEXT", "__PRELINK_DATA", "__PLK_DATA_CONST", "__PLK_TEXT_EXEC", "__PRELINK_INFO"}
    segments = macho(data)["segments"]
    extra = sorted((s for s in segments if s["name"] in names), key=lambda s: s["fileoff"])
    require(len(extra) == len(names) and {s["name"] for s in extra} == names, "missing prelink segments")
    start = extra[0]["fileoff"]
    require(all(s["fileoff"] + s["filesize"] <= start for s in segments
                if s["name"] not in names and s["filesize"]), "non-appended prelink data")
    out = bytearray(data[:start])
    prev = start
    for seg in extra:
        old, size = seg["fileoff"], seg["filesize"]
        require(size == seg["size"] and size and old >= prev and not any(data[prev:old]) and
                old + size <= len(data), "invalid prelink file layout")
        raw = data[old:old + size]
        prev = old + size
        keep = size
        if seg["name"] not in ("__PRELINK_TEXT", "__PRELINK_INFO"):
            require(len(seg["sections"]) == 1, "unexpected prelink sections")
            keep = (len(raw.rstrip(b"\0")) + 4095) & ~4095
            require(0 < keep <= size, "empty prelink section")
        at = len(out)
        require(at % 4096 == 0, "unaligned segment")
        struct.pack_into("<QQ", out, seg["command_offset"] + 40, at, keep)
        for sect in seg["sections"]:
            offset = sect["fileoff"] - old
            require(0 <= offset < keep and sect["size"] <= size - offset, "invalid prelink section")
            struct.pack_into("<QI", out, sect["command_offset"] + 40,
                             min(sect["size"], keep - offset), at + offset)
        out.extend(raw[:keep])
    require(not any(data[prev:]), "unexpected trailing prelink bytes")
    # Reparse the new load commands, then emulate zero-fill and file copying.
    after = {s["name"]: s for s in macho(out)["segments"]}
    for before in extra:
        seg = after[before["name"]]
        require(all(seg[key] == before[key] for key in ("va", "size", "initprot", "maxprot")),
                "VM layout changed")
        at = seg["fileoff"]
        loaded = out[at:at + seg["filesize"]].ljust(seg["size"], b"\0")
        require(loaded == data[before["fileoff"]:before["fileoff"] + before["size"]],
                "prelink content changed")
    return bytes(out)


CRYPTO = "com.apple.kec.corecrypto"
MODULES = {FAMILY, VOLUME, CRYPTO, ZLIB, "com.apple.driver.AppleEffaceableStorage",
           "com.apple.iokit.CoreAnalyticsFamily", "com.apple.iokit.IOCryptoAcceleratorFamily",
           "com.apple.kext.CoreTrust", "com.apple.security.AppleImage4"}


def check_dispatch(read, modules, by_name):
    """Check the 20H392 transport against *loaded* addresses, including inherited slots."""
    from build_storage import TABLE, CTOR, DTOR, META, OWN, INHERITED, PURE, METHODS
    module = {s["name"]: s for s in modules[FAMILY]["segments"]}

    def inside(key, address, size):
        seg = module[key]
        return seg["va"] <= address <= seg["va"] + seg["size"] - size

    def pointers(va, count):
        return struct.unpack(f"<{count}Q", read(va, count * 8))

    def table(va, count):
        require(read(va, 16) == bytes(16), "unexpected RTTI in block dispatch table")
        return pointers(va + 16, count)

    def words(va, count):
        return struct.unpack(f"<{count}I", read(va, count * 4))

    def page(pc, word):
        imm = ((word >> 5 & 0x7ffff) << 2) | (word >> 29 & 3)
        return (pc & ~4095) + ((imm - ((imm & 0x100000) << 1)) << 12)

    def branch(pc, word, target):
        offset = (word & 0x3ffffff) - ((word & 0x2000000) << 1)
        thunk = pc + offset * 4
        require(inside("__TEXT_EXEC", thunk, 12), "storage import thunk outside executable")
        adrp, ldr, br = words(thunk, 3)
        require(adrp & 0x9f00001f == 0x90000010 and ldr & 0xffc003ff == 0xf9400210
                and br == 0xd61f0200, "unrecognized storage import")
        slot = page(thunk, adrp) + (ldr >> 10 & 4095) * 8
        require(pointers(slot, 1) == (by_name[target],), "wrong IOService binding: " + target)

    require(inside("__DATA_CONST", TABLE + SLIDE, (METHODS + 2) * 8)
            and inside("__TEXT_EXEC", CTOR + SLIDE, 32)
            and inside("__TEXT_EXEC", DTOR + SLIDE, 4)
            and inside("__DATA", META + SLIDE, 0x50), "IOStorageFamily layout changed")
    base = table(TABLE + SLIDE, METHODS)
    service = table(by_name["__ZTV9IOService"], 168)
    pure = by_name["___cxa_pure_virtual"]
    require({i for i, p in enumerate(base) if p == pure} == PURE, "wrong abstract methods")
    for i, p in enumerate(base):
        if i in INHERITED:
            require(p == INHERITED[i] + SLIDE, f"storage method mismatch at {i}")
        elif i in OWN:
            require(i in PURE or inside("__TEXT_EXEC", p, 4), f"invalid base method at {i}")
        else:
            require(i < len(service) and p == service[i], f"wrong IOService method at {i}")

    ctor = CTOR + SLIDE
    w = words(ctor, 8)
    require(w[:2] == (0xa9bf7bfd, 0x910003fd) and w[2] >> 26 == 0x25
            and w[3] & 0x9f00001f == 0x90000008 and w[4] & 0xffc003ff == 0x91000108
            and w[5:] == (0xf9000008, 0xa8c17bfd, 0xd65f03c0)
            and page(ctor + 12, w[3]) + (w[4] >> 10 & 4095) == TABLE + SLIDE + 16,
            "wrong IOBlockStorageDevice constructor")
    branch(ctor + 8, w[2], "__ZN9IOServiceC2EPK11OSMetaClass")
    dtor, = words(DTOR + SLIDE, 1)
    require(dtor >> 26 == 5 and base[:2] == (DTOR + SLIDE + 4, DTOR + SLIDE + 8),
            "storage base destructor mismatch")
    branch(DTOR + SLIDE, dtor, "__ZN9IOServiceD2Ev")
    adrp, add, ret = words(base[7], 3)
    require(adrp & 0x9f00001f == 0x90000000 and add & 0xffc003ff == 0x91000000
            and ret == 0xd65f03c0 and page(base[7], adrp) + (add >> 10 & 4095) == META + SLIDE,
            "wrong IOBlockStorageDevice metaclass")
    concrete = table(by_name["__ZTV10M1721Block"], METHODS)
    methods = {value for name, value in by_name.items()
               if name.startswith(("__ZN10M1721Block", "__ZNK10M1721Block"))}
    for i, p in enumerate(concrete):
        require((p in methods if i in OWN else p == base[i]) and p != pure,
                f"incorrect M1721Block dispatch at {i}")
    require(any(name.startswith("__ZN10M1721Block16doAsyncReadWriteE") and p == concrete[184]
                for name, p in by_name.items()),
            "missing read transport")


def check_decompressors(read, code, const):
    """The D20AP extension registers types 13/14 without plist match keys.

    Its pinned start routine loops over ten {type, registration} pairs.
    Odd types use inline data, even types use the resource fork callbacks.
    """
    table = const["va"] + 0x1728
    require(table + 10 * 16 <= const["va"] + const["filesize"], "short decmpfs table")
    pairs = list(struct.iter_unpack("<QQ", read(table, 10 * 16)))
    for i, kind in enumerate((3, 4, 7, 8, 9, 10, 11, 12, 13, 14)):
        require(pairs[i] == (kind, table - (96 if kind % 2 else 48)), "wrong decmpfs registration")
    version, *callbacks = struct.unpack("<6Q", read(table - 48, 48))
    require(version == 3 and all(pc % 4 == 0 and code["va"] <= pc < code["va"] + code["filesize"]
                                 for pc in callbacks), "invalid resource fork callbacks")


def check_cache(image, np):
    """Reparse the compact image by VA as XNU will see it, independent of file ordering."""
    from build_storage import symbols
    import hmac
    kernel = np.macho(image)
    segments = kernel["segments"]

    def read(va, size):
        at = np.backed_offset(segments, va, size, len(image))
        return image[at:at + size]

    info, = [s for s in segments if s["name"] == "__PRELINK_INFO"]
    records = np.unserialize_xml(read(info["va"], info["filesize"]))["_PrelinkInfoDictionary"]
    entries = {r["CFBundleIdentifier"]: r for r in records}
    require(len(entries) == len(records) and
            {key for key, e in entries.items() if not e.get("OSKernelResource")} == MODULES,
            "unexpected prelink component set")
    require(entries[CRYPTO].get("AppleKernelExternalComponent") is True and
            entries[CRYPTO].get("AppleNeedsTEXTSegmentHash") is True,
            "original provider startup policy missing")
    modules = {}
    heads = []
    for key in sorted(MODULES):
        entry = entries[key]
        require(entries.keys() >= entry["OSBundleLibraries"].keys(), "unresolved dependency: " + key)
        head = entry["_PrelinkExecutableLoadAddr"]
        heads.append(head)
        mod = np.macho(image, np.backed_offset(segments, head, 32, len(image)))
        require(mod["kind"] == 11 and any(cmd == 0x1e for cmd, _, _ in mod["commands"]),
                "expected a split MH_KEXT_BUNDLE: " + key)
        modules[key] = mod
        code, = [s for s in mod["segments"] if s["name"] == "__TEXT_EXEC"]
        addr, _, _, start, stop = struct.unpack("<5Q", read(entry["_PrelinkKmodInfo"] + 156, 40))
        require(addr == head == entry["_PrelinkExecutableSourceAddr"] and code["initprot"] == 5
                and all(code["va"] <= pc <= code["va"] + code["filesize"] - 4 and pc % 4 == 0
                        for pc in (start, stop)), "invalid kmod address or entry: " + key)
    index, = [t for s in segments if s["name"] == "__PRELINK_TEXT" for t in s["sections"]
              if t["name"] == "__macho_list"]
    require(read(index["va"], index["size"]) == struct.pack(f"<{len(heads)}Q", *sorted(heads)),
            "sparse index disagrees with metadata")
    crypto = {t["name"]: read(t["va"], t["size"]) for s in modules[CRYPTO]["segments"]
              for t in s["sections"] if t["name"] in ("__fips_hmacs", "__text")}
    require(hmac.compare_digest(crypto["__fips_hmacs"], hmac.digest(b"\0", crypto["__text"], "sha256")),
            "original corecrypto text integrity mismatch")
    by_name = {n: va for n, kind, va in symbols(image, kernel) if kind & 0xee == 0xe}
    check_dispatch(read, modules, by_name)
    personality = entries[ZLIB]["IOKitPersonalities"][ZLIB]
    require(personality.get("CFBundleIdentifier") == ZLIB
            and personality.get("IOProviderClass") == "IOResources"
            and personality.get("IOResourceMatch") == "IOBSD"
            and personality.get("com.apple.AppleFSCompression.providesType4") is True,
            "missing IOBSD decmpfs type 4 provider")
    code, = [s for s in modules[ZLIB]["segments"] if s["name"] == "__TEXT_EXEC"]
    require(hashlib.sha256(read(code["va"], code["filesize"])).hexdigest() == ZLIB_TEXT_HASH,
            "unexpected D20AP file decompressor code")
    const, = [s for s in modules[ZLIB]["segments"] if s["name"] == "__DATA_CONST"]
    check_decompressors(read, code, const)
    print(f"OK  {len(MODULES)} split extensions, decmpfs types 4 and 14, sparse index, "
          "corecrypto text integrity and 190 block methods")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--ipsw", type=Path, required=True)
    cli.add_argument("--kernel", type=Path, required=True, help="storage-input.macho")
    cli.add_argument("--output", type=Path, help="write a local prelinked kernel, must not exist")
    args = cli.parse_args()
    sys.path.insert(0, str(PRELINK))
    import native_prelink as np
    from emit_prelink import emit
    native = args.kernel.read_bytes()
    entry = validate_kernel(native, storage_input=True)
    original = load_cache(args.ipsw)
    adt = (ROOT / "out/m1721-test.adt").read_bytes()
    require(check_disk_properties(decode_adt(adt)["/device-tree/chosen"], OS["verification"]),
            "run map_storage.py before prelink")
    lean = omit_debug_records(native, np.macho)
    exports = np.exports(lean, np.macho(lean))
    require(validate_kernel(lean, storage_input=True) == entry and
            np.exports(native, np.macho(native)) == exports,
            "kernel entry or exported symbols changed")
    print(f"OK  omitted {len(native) - len(lean)} bytes of local N_STAB records from boot copy")
    # Align VM ranges for both 4K and grouped 16K boots. The compact file
    # offsets remain 4K-aligned since DarwinBoot copies each segment by VA.
    image, report = emit(lean, original, [VOLUME, ZLIB], SLIDE, page_size=16384)
    require(set(report["components"]) == MODULES, "incomplete APFS dependency set")
    small = compact(image, np.macho)
    grouped = "m1721-vm-page-size" in decode_adt(adt)["/device-tree/chosen"]
    require(validate_kernel(small, grouped=grouped) == entry, "native entry changed")
    check_cache(small, np)
    targets = {b["new_target"] for b in report["bindings"] if b["module"] == ZLIB and b["kind"] == "kernel"}
    require({"_register_decmpfs_decompressor", "_unregister_decmpfs_decompressor"} <=
            {name for addr in targets for name in exports.get(addr, ())}, "missing decmpfs bindings")
    files = read_volume(fat_volume(small, adt, NATIVE_SIZE))
    require(files == {b"KERNEL     ": small, b"KERNEL  ADT": adt}, "FAT readback failed")
    print("OK  bindings:", report["pointer_counts"])
    print(f"OK  DarwinBoot zero-fill and FAT round trip: {len(image)} -> {len(small)} bytes")
    if args.output:
        with args.output.open("xb") as f:
            f.write(small)
        print(args.output, hashlib.sha256(small).hexdigest())


if __name__ == "__main__":
    main()
