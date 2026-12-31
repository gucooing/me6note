"""Check the original D20AP storage interfaces and DarwinBoot file layout locally.

A successful link does not qualify C++ dispatch, extension startup, or mounts.
This tool never sends a kernelcache to a build service or a phone.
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
from pack_firmware import NATIVE_SIZE, fat_volume, read_volume, validate_kernel

PRELINK = ROOT / ".local/ref/UniXNU/kits/XnuPrelink"
VOLUME = "com.apple.filesystems.apfs"
FAMILY = "com.apple.iokit.IOStorageFamily"
SLIDE = -0x1000000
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


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--ipsw", type=Path, required=True)
    cli.add_argument("--kernel", type=Path, required=True)
    args = cli.parse_args()
    sys.path.insert(0, str(PRELINK))
    from native_prelink import macho
    from emit_prelink import emit
    native = args.kernel.read_bytes()
    entry = validate_kernel(native)
    original = load_cache(args.ipsw)
    adt = (ROOT / "out/m1721-test.adt").read_bytes()
    require(check_disk_properties(decode_adt(adt)["/device-tree/chosen"], OS["verification"]),
            "run map_storage.py for an accurate FAT size check")
    image, report = emit(native, original, [VOLUME], SLIDE, page_size=4096)
    require({VOLUME, FAMILY} <= set(report["components"]), "incomplete APFS dependency set")
    small = compact(image, macho)
    require(validate_kernel(small) == entry, "native entry changed")
    files = read_volume(fat_volume(small, adt, NATIVE_SIZE))
    require(files == {b"KERNEL     ": small, b"KERNEL  ADT": adt}, "FAT readback failed")
    print("OK  storage components:", ", ".join(report["components"]))
    print("OK  bindings:", report["pointer_counts"])
    print(f"OK  DarwinBoot zero-fill and FAT round trip: {len(image)} -> {len(small)} bytes")
    print("Host layout only. The standalone kernel starts source CoreCrypto. "
          "Prelinked startup and IOBlockStorageDevice dispatch remain unverified.")


if __name__ == "__main__":
    main()
