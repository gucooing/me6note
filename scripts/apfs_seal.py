"""Read-only preflight for the two 4 KiB, single-volume APFS images in 20H392.

Checks the on-disk seal metadata and compares the filesystem tree root with
the matching restore input. This does not verify a signature or authorize a boot.
"""
import argparse
from functools import lru_cache
import hashlib
from pathlib import Path
import struct
from typing import NamedTuple
import uuid
import zipfile

from apfs_boot_files import check_boot_files
from check_board import OS, ROOT, restore_identity
from code_directory import check_macho, trust_hashes
from install_metadata import boot_verifier
from root_volumes import apfs_size, require, volume_blob, volume_superblock

BLOCK = 4096
SEALED = 0x20  # APFS_INCOMPAT_SEALED_VOLUME
NOHEADER = 8  # OMAP_VAL_NOHEADER


class VolumeInfo(NamedTuple):
    uuid: str
    xid: int
    snapshots: int
    sealed: bool
    integrity_oid: int


def u64(data, offset):
    return struct.unpack_from("<Q", data, offset)[0]


def check_object(block):
    """Verify Fletcher-64 on an APFS object that has an obj_phys_t header."""
    require(len(block) == BLOCK, "short APFS object")
    a = b = 0
    for word, in struct.iter_unpack("<I", block[8:]):
        a += word
        b += a
    mod = 0xffffffff
    lo = mod - (a + b) % mod
    hi = mod - (a + lo) % mod
    require((lo, hi) == struct.unpack_from("<II", block), "bad APFS object checksum")
    return block


def checkpoint_volumes(read, extent):
    """Audit the checkpoint descriptor rings of the immutable 20H392 images.

    In both images each populated checkpoint consists of one final map and
    one NXSB. Block zero is a separate copy with different write counters.
    A checkpoint XID is not a snapshot XID or even necessarily the volume XID.
    """
    first = check_object(read(0))
    apfs_size(first, extent)
    count, = struct.unpack_from("<I", first, 104)
    base = u64(first, 112)
    require(2 <= count <= 64 and 0 < base <= extent // BLOCK - count,
            "unsupported checkpoint descriptor area")
    result = {}
    occupied = set()
    used = set()
    for index in range(count):
        nx = read(base + index)
        if not any(nx):
            continue
        occupied.add(index)
        if nx[32:36] != b"NXSB":
            continue
        check_object(nx)
        xid = u64(nx, 16)
        start = (index - 1) % count
        require(0 < xid <= u64(first, 16) and xid not in result and
                u64(nx, 8) == 1 and u64(nx, 24) == 0x80000001 and
                nx[32:48] == first[32:48] and nx[72:88] == first[72:88] and
                nx[104:128] == first[104:128] and u64(nx, 184) == u64(first, 184) and
                struct.unpack_from("<II", nx, 136) == (start, 2) and
                struct.unpack_from("<I", nx, 128)[0] == (index + 1) % count,
                "invalid checkpoint descriptor")
        cmap = check_object(read(base + start))
        require(struct.unpack_from("<QQIII", cmap, 8) == (base + start, xid, 0x4000000c, 0, 1)
                and 0 < struct.unpack_from("<I", cmap, 36)[0] <= (BLOCK - 40) // 40,
                "invalid checkpoint map")
        used.update((start, index))
        result[xid] = volume_superblock(lambda n: check_object(read(n)), extent, nx=nx)
        if xid == u64(first, 16):
            require(nx[8:192] == first[8:192], "active checkpoint differs from block zero")
    require(used == occupied and u64(first, 16) in result, "incomplete checkpoint descriptors")
    return sorted(result.items())


def lookup(read, omap, oid, xid):
    """Find the newest volume mapping at or before xid in a fixed-size OMAP tree."""
    obj = check_object(read(omap))
    require(u64(obj, 8) == omap and struct.unpack_from("<I", obj, 24)[0] == 0x4000000b,
            "invalid volume object map")
    address = u64(obj, 48)
    parent = None
    while True:
        node = check_object(read(address))
        root = parent is None
        kind = 0x40000002 if root else 0x40000003
        require(u64(node, 8) == address and struct.unpack_from("<II", node, 24) == (kind, 11),
                "wrong volume object map node")
        flags, level, count, off, length = struct.unpack_from("<HHIHH", node, 32)
        end = BLOCK - (40 if root else 0)
        require(level <= 8 and (root or level + 1 == parent) and
                flags == (4 | int(root) | (2 if level == 0 else 0)) and off == 0 and
                0 < count * 4 <= length <= end - 56, "invalid volume map layout")
        previous = best = None
        for i in range(count):
            key, value = struct.unpack_from("<HH", node, 56 + 4 * i)
            at = 56 + length + key
            require(at + 16 <= end - value and value >= (8 if level else 16), "invalid map offsets")
            pair = struct.unpack_from("<QQ", node, at)
            require(previous is None or previous < pair, "unsorted volume object map")
            previous = pair
            if pair <= (oid, xid):
                best = pair, end - value
        require(best is not None, "no mapping for APFS object")
        pair, at = best
        if level:
            parent, address = level, u64(node, at)
            continue
        state, size, address = struct.unpack_from("<IIQ", node, at)
        require(pair[0] == oid and pair[1] and state in (0, NOHEADER) and size == BLOCK,
                "missing or unsupported APFS mapping")
        data = read(address)
        if state == 0:
            check_object(data)
            require(struct.unpack_from("<QQ", data, 8) == pair, "volume object identity mismatch")
        return data, state


def check_tree_root(read, volume, expected):
    """20H392 hashes the entire 4 KiB sealed root node, including its zeroed header area."""
    omap, xid = u64(volume, 128), u64(volume, 16)
    meta, state = lookup(read, omap, u64(volume, 1024), xid)
    obj_type, _, version, flags, algorithm, offset, broken = struct.unpack_from("<6IQ", meta, 24)
    require(state == 0 and obj_type == 0x1e and (version, flags, algorithm, broken) == (2, 0, 1, 0)
            and 128 <= offset <= BLOCK - 32, "invalid or broken integrity metadata")
    root, state = lookup(read, omap, u64(volume, 136), xid)
    require(state == NOHEADER and root[:32] == bytes(32) and
            struct.unpack_from("<H", root, 32)[0] & 0x19 == 0x19, "expected a hashed APFS tree root")
    require(hashlib.sha256(root).digest() == meta[offset:offset + 32] == expected,
            "APFS tree, integrity object and restore root hash disagree")


def inspect_volume(read, volume, target, name, expected_hash):
    """Check one checkpoint's volume and snapshot tree independently."""
    ident = str(uuid.UUID(bytes=volume[240:256])).upper()
    require(ident == target and struct.unpack_from("<H", volume, 964)[0] == (0 if name == "SystemOS" else 1),
            f"{name}: unexpected APFS volume identity or role")
    snapshots = u64(volume, 216)
    snap_oid = u64(volume, 152)
    snap = check_object(read(snap_oid))
    require(u64(snap, 8) == snap_oid and 0 < u64(snap, 16) <= u64(volume, 16) and
            struct.unpack_from("<II", snap, 24) == (0x40000002, 0x10) and
            bool(struct.unpack_from("<I", snap, 36)[0]) == bool(snapshots),
            f"{name}: inconsistent snapshot tree")
    sealed = bool(u64(volume, 56) & SEALED)
    require(sealed == bool(u64(volume, 1024)) == bool(u64(volume, 1032)),
            f"{name}: inconsistent APFS integrity/extent metadata")
    if sealed:
        check_tree_root(read, volume, expected_hash)
    return VolumeInfo(ident, u64(volume, 16), snapshots, sealed, u64(volume, 1024))


def inspect_disk(path, profile, blob, *, cryptex, boot_files=False, verify_install=None):
    name = "SystemOS" if cryptex else "OS"
    spec = profile["verification"][name]
    base = 0 if cryptex else 34 * 512
    size = spec["sectors"] * 512
    extent = size - base - (0 if cryptex else 33 * 512)
    require(path.stat().st_size == size, f"{name}: wrong raw disk size")
    require(len(blob) == 208 and struct.unpack_from("<4I", blob) == (2, 0, 1, 32),
            f"{name}: unsupported root hash format")
    with path.open("rb") as disk:
        @lru_cache(maxsize=128)
        def read(number):
            require(0 <= number < extent // BLOCK, f"{name}: APFS object out of bounds")
            disk.seek(base + number * BLOCK)
            data = disk.read(BLOCK)
            require(len(data) == BLOCK, f"{name}: truncated block")
            return data

        target = spec["volume_uuid"] if cryptex else profile["payload"]["adt"]["root_match_volume_uuid"]
        checkpoints = checkpoint_volumes(read, extent)
        reports = [(xid, inspect_volume(read, v, target, name, blob[16:48])) for xid, v in checkpoints]
        if boot_files:
            for xid, report in reports:
                print(f"{name}  checkpoint={xid}  volume_xid={report.xid}  "
                      f"snapshots={report.snapshots}  sealed={report.sealed}")

        # Only the newest checkpoint, checked against block zero, supplies files.
        _, volume = checkpoints[-1]
        _, active = reports[-1]
        if boot_files and not active.sealed:
            @lru_cache(maxsize=64)
            def fetch(oid):
                node, state = lookup(read, u64(volume, 128), oid, u64(volume, 16))
                require(not state, "unexpected headerless file tree node")
                return node

            check_boot_files(fetch, read, u64(volume, 136), profile["verification"]["boot_files"], verify_install)
        return active


def check_images(archive, identity, folder):
    os_blob = volume_blob(archive, identity, OS["verification"])
    sys_blob = volume_blob(archive, identity, OS["verification"], cryptex=True)
    install = boot_verifier(archive, identity, OS["verification"]["boot_files"])
    trust = trust_hashes(archive, identity, cryptex=False)

    def verify(path, inode, stream, data):
        install(path, inode, stream, data)
        slots = check_macho(data, trust)
        print(f"OK  {path}: {slots} code slots (4 KiB), CDHash matches StaticTrustCache")

    system = inspect_disk(folder / "OS.raw", OS, os_blob, cryptex=False, boot_files=True, verify_install=verify)
    cryptex = inspect_disk(folder / "SystemOS.raw", OS, sys_blob, cryptex=True)
    require(cryptex.sealed, "missing 20H392 SystemOS seal")
    for name, info in (("OS", system), ("SystemOS", cryptex)):
        print(f"{name}  {info.uuid}  xid={info.xid}  snapshots={info.snapshots}  "
              f"sealed={info.sealed}  integrity_oid={info.integrity_oid}")
        if info.sealed:
            print(f"OK  {name} SHA-256 of APFS tree root matches integrity metadata and restore component")
    if not system.sealed or not system.snapshots:
        print("ROOTAUTH BLOCKED  OS lacks a sealed boot snapshot. The SystemOS cryptex cannot supply it.")
    print("D20AP Erase and Update share this OS. The SystemVolume IM4P requires personalization.")
    return os_blob, system


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--ipsw", type=Path, default=ROOT / ".local/ipsw" / OS["ipsw"]["url"].split("/")[-1])
    cli.add_argument("--folder", type=Path, default=ROOT / ".local/volumes" / OS["ipsw"]["build"])
    cli.add_argument("--require-sealed-root", action="store_true",
                     help="exit 3 if the OS lacks a seal or snapshots, without attempting authentication")
    args = cli.parse_args()
    with zipfile.ZipFile(args.ipsw) as archive:
        _, system = check_images(archive, restore_identity(archive), args.folder)
    if args.require_sealed_root and (not system.sealed or not system.snapshots):
        cli.exit(3)


if __name__ == "__main__":
    main()
