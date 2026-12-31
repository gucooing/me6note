"""Prelink D20AP storage locally. Only accepts a storage-specific XNU input.

Keep the resulting kernelcache on the build host. Passing these checks does
not demonstrate extension startup, media discovery or a mounted filesystem.
"""
import argparse
import hashlib
from pathlib import Path
import plistlib
import struct
import sys
import zipfile

from check_board import ROOT, OS, decode_adt, require
from disk_maps import check_disk_properties
from build_storage import FAMILY, SLIDE
from pack_firmware import NATIVE_SIZE, fat_volume, read_volume, validate_kernel

PRELINK = ROOT / ".local/ref/UniXNU/kits/XnuPrelink"
VOLUME = "com.apple.filesystems.apfs"
ARM64_HASH = "ae36144edbd1aebce562b662ed0c19053c95026d0950eeab5c9e695fe72e2f71"


def load_cache(ipsw):
    """The pinned kernelcache is an IM4P with one ordinary ARM64 slice."""
    import lzfse
    with zipfile.ZipFile(ipsw) as z:
        manifest = z.read("BuildManifest.plist")
        require(hashlib.sha256(manifest).hexdigest() == OS["verification"]["manifest_sha256"],
                "unexpected build manifest")
        identity, = [entry for entry in plistlib.loads(manifest)["BuildIdentities"]
                     if entry["Info"]["DeviceClass"] == OS["ipsw"]["device_class"]
                     and entry["Info"]["RestoreBehavior"] == "Erase"]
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
MODULES = {FAMILY, VOLUME, CRYPTO, "com.apple.driver.AppleEffaceableStorage",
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
    print("OK  8 split extensions, sparse index, corecrypto text integrity and 190 block methods")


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
    image, report = emit(native, original, [VOLUME], SLIDE, page_size=4096)
    require(set(report["components"]) == MODULES, "incomplete APFS dependency set")
    small = compact(image, np.macho)
    require(validate_kernel(small) == entry, "native entry changed")
    check_cache(small, np)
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
