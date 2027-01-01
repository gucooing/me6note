"""Verify the complete ARM64 dyld cache set in the original 20H392 SystemOS."""
import argparse
import ctypes
from functools import lru_cache
import hashlib
from pathlib import Path
import struct
import subprocess
import sys
import zipfile

from apfs_boot_files import BLOCK, CHUNK, records
from apfs_seal import NOHEADER, check_object, check_tree_root, lookup, u64
from check_board import ROOT, OS, restore_identity
from code_directory import check_code_slots, trust_hashes
from root_volumes import require, volume_blob, volume_superblock
from verify_port import REF, fetch

LIB = "2fcb0809f5879697c6f97df8058e9f7b1df96e0d"
NAME = "dyld_shared_cache_arm64"
PATH = "System/Library/Caches/com.apple.dyld"
PAGE = 16384  # SystemOS file hash granularity, independent of the 4 KiB VM page.
BASE, LIMIT = 0x180000000, 0x280000000  # osfmk/mach/shared_region.h


def decoder(download):
    """Compile the pinned MIT libzbitmap release locally. No kernel dependency."""
    folder = REF / "libzbitmap"
    if download:
        fetch(folder, "https://github.com/eafer/libzbitmap.git", LIB)
    for name, expected in (
        ("libzbitmap.c", "364cc02c00b138241b57d4f0fe512e7c6ec5de4c6f8d4de47df494636f7585cd"),
        ("libzbitmap.h", "a215cdcde2255ea551d15d69db0e301667d0fce659d3da73861f0cf255e9613b"),
    ):
        data = (folder / name).read_bytes().replace(b"\r\n", b"\n")
        require(hashlib.sha256(data).hexdigest() == expected, f"unexpected {name}")
    target = ROOT / "out" / ("libzbitmap.dll" if sys.platform == "win32" else "libzbitmap.so")
    target.parent.mkdir(exist_ok=True)
    subprocess.run(["zig", "cc", "-shared", "-O2", folder / "libzbitmap.c", "-o", target], check=True)
    decode = ctypes.CDLL(str(target)).zbm_decompress
    decode.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t,
                       ctypes.POINTER(ctypes.c_size_t)]
    buf = ctypes.create_string_buffer(CHUNK)

    def inflate(piece, length):
        size = ctypes.c_size_t()
        require(piece.startswith(b"ZBM\x09") and
                decode(buf, length, piece, len(piece), ctypes.byref(size)) == 0
                and size.value == length, "bad LZBITMAP chunk")
        return buf.raw[:length]
    return inflate


def resource(raw, size, inflate):
    """A type-14 resource starts with a table of absolute 64 KiB chunk offsets."""
    count = (size + CHUNK - 1) // CHUNK
    header = (count + 1) * 4
    require(0 < size <= 600 << 20 and header < len(raw), "invalid type 14 length")
    offsets = struct.unpack_from(f"<{count + 1}I", raw)
    require(offsets[0] == header and offsets[-1] == len(raw), "bad type 14 table")
    for i, (start, end) in enumerate(zip(offsets, offsets[1:])):
        length = min(CHUNK, size - i * CHUNK)
        require(start < end <= len(raw) and end - start <= length + 1, "bad type 14 offsets")
        piece = bytes(raw[start:end])
        if piece[0] == 0xff:
            require(len(piece) == length + 1, "truncated uncompressed chunk")
            yield piece[1:]
        else:
            yield inflate(piece, length)


def extents(read, number, level=1):
    """This SystemOS uses a physical, two-level, fixed-key FEXT tree."""
    data = check_object(read(number))
    kind, sub, flags, depth, count, offset, size = struct.unpack_from("<IIHHIHH", data, 24)
    end = BLOCK - (40 if level else 0)
    require(u64(data, 8) == number and sub == 31 and level == depth and not offset and
            (kind, flags) == ((0x40000002, 5) if level else (0x40000003, 6))
            and 0 < count * 4 <= size <= end - 56, "invalid SystemOS extent tree")
    for i in range(count):
        key, val = struct.unpack_from("<HH", data, 56 + i * 4)
        start = 56 + size + key
        require(start + 16 <= end - val and val >= (8 if level else 16), "bad FEXT offsets")
        if level:
            yield from extents(read, u64(data, end - val), 0)
        else:
            yield (*struct.unpack_from("<QQ", data, start), *struct.unpack_from("<QQ", data, end - val))


def read_stream(disk, runs, blocks):
    result = bytearray()
    for offset, size, block in runs:
        require(offset == len(result) and 0 < size <= (200 << 20) - offset and size % BLOCK == 0
                and 0 < block <= blocks - size // BLOCK, "invalid cache file extent")
        disk.seek(block * BLOCK)
        result.extend(disk.read(size))
        require(len(result) == offset + size, "short SystemOS read")
    require(result, "missing cache stream")
    return result


def sealed_pages(chunks, digests, size):
    """Yield each verified logical page with its SHA-256, including the signature."""
    seen = 0
    for chunk in chunks:
        require(chunk and len(chunk) % PAGE == 0, "unaligned cache data")
        view = memoryview(chunk)
        for offset in range(0, len(view), PAGE):
            expected = next(digests, None)
            page = view[offset:offset + PAGE]
            digest = hashlib.sha256(page).digest()
            require(seen < size and expected == (seen, digest),
                    f"SystemOS file hash mismatch at {seen:#x}")
            yield seen, page, digest
            seen += PAGE
    require(0 < seen == size and next(digests, None) is None, "incomplete cache file hashes")


def verify_pages(chunks, digests, size, trust):
    """Reuse the APFS page digests up to codeLimit, retaining only the signature and header."""
    hashes, signature = bytearray(), bytearray()
    for at, page, digest in sealed_pages(chunks, digests, size):
        if at == 0:
            head = bytes(page)
            limit, length = struct.unpack_from("<QQ", head, 40)
            require(limit and limit % PAGE == 0 and 0 < length <= 2 << 20
                    and limit + length == size, "unexpected cache signature range")
        if at < limit:
            hashes.extend(digest)
        else:
            signature.extend(page)
    return head, check_code_slots(signature, limit, 14, hashes, trust)


def cache_file(oid, tree, stream, inflate, trust, *, main=False):
    entries = tree(oid)
    kind, _, inode = next(entries, (0, None, None))
    require(kind == 3 and len(inode) >= 92 and u64(inode, 8) == oid and
            struct.unpack_from("<I", inode, 72)[0] == 0 and
            struct.unpack_from("<H", inode, 80)[0] == 0o100755, "invalid cache inode")
    compressed = bool(struct.unpack_from("<I", inode, 68)[0] & 0x20)
    if compressed:
        attrs = {k[2:]: v for t, k, v in entries if t == 4}
        raw = attrs.get(b"com.apple.decmpfs\0", b"")
        fork = attrs.get(b"com.apple.ResourceFork\0", b"")
        require(len(raw) == 20 and struct.unpack_from("<HH4sI", raw) == (2, 16, b"fpmc", 14)
                and len(fork) == 52 and struct.unpack_from("<HH", fork) == (1, 48), "expected type 14")
        size = u64(raw, 12)
        oid, length, alloc = struct.unpack_from("<3Q", fork, 4)
        body = stream(oid)
        require(size == u64(inode, 84) and length <= alloc == len(body) < length + BLOCK,
                "invalid compressed cache extent")
        chunks = resource(memoryview(body)[:length], size, inflate)
        entries = tree(oid)
    else:
        body = stream(oid)
        size = len(body)
        chunks = [body]

    def hashes():
        for kind, key, val in entries:
            if kind == 13:
                require(len(key) == 8 and key[7] == 1 and len(val) == 35
                        and val[:3] == b"\x04\0\x20", "unsupported SystemOS hash record")
                yield int.from_bytes(key[:7], "little"), val[3:]

    head, slots = verify_pages(chunks, hashes(), size, trust)
    if main:
        require(not compressed and size == 393216, "unexpected main dyld cache")
        head = bytes(body)
    return head, size, compressed, slots


def mappings(header, size, address):
    require(header[:16] == b"dyld_v1   arm64\0" and struct.unpack_from("<I", header, 216)[0] == 2,
            "expected ARM64 iOS cache")
    at, count = struct.unpack_from("<II", header, 16)
    sign, length = struct.unpack_from("<QQ", header, 40)
    require(at == 512 and 1 <= count <= 4 and u64(header, 224) == address
            and sign > 0 and length > 0 and sign + length == size, "invalid cache layout")
    result = []
    for i in range(count):
        va, span, offset, maximum, current = struct.unpack_from("<3QII", header, at + 32 * i)
        require(0 < span <= sign - offset and (va | span | offset) % PAGE == 0
                and (maximum, current) in ((5, 5), (3, 1), (3, 3), (1, 1))
                and (va >= result[-1][1] if i else va == address and offset == 0),
                "invalid dyld mapping")
        result.append((va, va + span, current))
    return result


def check_set(names, get):
    main, total, _, slots = get(NAME, main=True)
    start, span, slide = struct.unpack_from("<3Q", main, 224)
    require(start == BASE and 0 < span <= LIMIT - BASE - slide, "cache exceeds XNU ARM64 region")
    ranges = mappings(main, len(main), BASE)
    index, count = struct.unpack_from("<II", main, 392)
    require(count == 42 and 512 <= index <= len(main) - 56 * count, "unexpected dyld subcache table")
    expected = {}
    for i in range(count):
        ident, offset, suffix = struct.unpack_from("<16sQ32s", main, index + 56 * i)
        name = NAME + suffix.rstrip(b"\0").decode("ascii")
        require(name not in expected and suffix.startswith(b"."), "duplicate or invalid subcache")
        expected[name] = (ident, BASE + offset)
    symbols = NAME + ".symbols"
    expected[symbols] = (main[400:416], BASE + span)
    require(names == {NAME, *expected} and len(names) == 44 and
            len({main[88:104], *(item[0] for item in expected.values())}) == 44,
            "missing or duplicate dyld cache")
    compressed = []
    for name, (ident, addr) in expected.items():
        header, size, packed, nslots = get(name)
        require(header[88:104] == ident, f"{name}: subcache UUID mismatch")
        regions = mappings(header, size, addr)
        if name != symbols:
            require(ranges[-1][1] <= addr and regions[-1][1] <= BASE + span, "subcache overlap")
            ranges.extend(regions)
        if packed:
            compressed.append(name)
        total += size
        slots += nslots
    require(len(compressed) == 3, "unexpected type 14 file count")
    offset, images = struct.unpack_from("<II", main, 448)
    require(images == 2705 and 512 <= offset <= len(main) - 32 * images, "invalid image list")
    needed = {b"/usr/lib/libSystem.B.dylib", b"/usr/lib/libobjc.A.dylib", b"/usr/lib/system/libdyld.dylib",
              b"/usr/lib/system/libdispatch.dylib", b"/usr/lib/system/libsystem_kernel.dylib"}
    for i in range(images):
        address, _, _, at, _ = struct.unpack_from("<3QII", main, offset + 32 * i)
        end = main.find(b"\0", at, at + 1024)
        require(0 < at < end and any(a <= address < b and prot == 5 for a, b, prot in ranges),
                "invalid dyld image path or executable address")
        needed.discard(bytes(main[at:end]))
    require(not needed, f"missing dyld images: {needed}")
    print(f"OK  {len(names)} ARM64 files, {total} bytes, {total // PAGE} sealed page hashes")
    print(f"OK  {slots} code slots (16 KiB), all CDHashes match Cryptex1,SystemTrustCache")
    print("COMPATIBILITY  Stock XNU 8796 with 4 KiB VM pages rejects 16 KiB CodeDirectories")
    print("OK  decmpfs type 14:", ", ".join(compressed))
    print(f"OK  {images} images, {len(ranges)} mappings, {BASE:#x}..{BASE + span:#x}, max slide {slide:#x}")
    print("OK  cache contains libSystem.B, libobjc.A, libdyld, libdispatch and libsystem_kernel")


def verify(disk, hash_root, inflate, trust):
    spec = OS["verification"]["SystemOS"]
    size = spec["sectors"] * 512
    require(hashlib.file_digest(disk, "sha256").hexdigest() == spec["sha256"], "wrong SystemOS disk")

    @lru_cache(maxsize=128)
    def read(n):
        require(0 <= n < size // BLOCK, "SystemOS block out of range")
        disk.seek(n * BLOCK)
        return disk.read(BLOCK)

    volume = volume_superblock(lambda n: check_object(read(n)), size)
    check_tree_root(read, volume, hash_root)

    @lru_cache(maxsize=64)
    def node(oid):
        data, state = lookup(read, u64(volume, 128), oid, u64(volume, 16))
        require(state == NOHEADER, "expected hashed SystemOS filesystem node")
        return data

    def tree(oid):
        return records(node, u64(volume, 136), oid, digest=hash_root)

    def listing(oid):
        children = {}
        for kind, key, val in tree(oid):
            if kind == 9:
                require(len(key) >= 6 and (int.from_bytes(key[:4], "little") & 1023) == len(key) - 4
                        and key[-1] == 0 and len(val) >= 18, "bad SystemOS directory record")
                name = key[4:-1].decode("utf8")
                require(name not in children, "duplicate SystemOS name")
                children[name] = u64(val, 0)
        return children

    directory = 2
    for component in PATH.split("/"):
        directory = listing(directory).get(component)
        require(directory, f"missing SystemOS directory: {component}")
    files = listing(directory)
    require(NAME in files, "missing ARM64 shared cache")
    runs = {}
    for oid, offset, length, block in extents(read, u64(volume, 1032)):
        runs.setdefault(oid, []).append((offset, length, block))

    def get(name, main=False):
        return cache_file(files[name], tree, lambda oid: read_stream(disk, runs.get(oid, []), size // BLOCK),
                          inflate, trust, main=main)

    check_set(set(files), get)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fetch", action="store_true", help="fetch the pinned libzbitmap source")
    parser.add_argument("--ipsw", type=Path, default=ROOT / ".local/ipsw" / OS["ipsw"]["url"].split("/")[-1])
    parser.add_argument("--disk", type=Path, default=ROOT / ".local/volumes/20H392/SystemOS.raw")
    args = parser.parse_args()
    with zipfile.ZipFile(args.ipsw) as z:
        identity = restore_identity(z)
        blob = volume_blob(z, identity, OS["verification"], cryptex=True)
        trust = trust_hashes(z, identity, cryptex=True)
    with args.disk.open("rb") as disk:
        verify(disk, blob[16:48], decoder(args.fetch), trust)
