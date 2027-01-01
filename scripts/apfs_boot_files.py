"""Walk 20H392 filesystem trees and read the two type-4 boot executables."""
import hashlib
import struct
import zlib

from root_volumes import require

BLOCK = 4096
CHUNK = 65536


def records(fetch, root, target, parent=None, *, digest=None, tree_base=None):
    """Walk only FS-tree branches covering this object ID, including split keys."""
    data = fetch(root)
    kind, subtype, flags, level, count, offset, length = struct.unpack_from("<IIHHIHH", data, 24)
    top = parent is None
    end = BLOCK - (40 if top else 0)
    expected = int(top) | (2 if level == 0 else 0)
    if digest is not None:
        # Hashed, headerless nodes carry a child offset relative to the
        # tree's root OID, followed by the SHA-256 of the entire child.
        require(data[:32] == bytes(32) and hashlib.sha256(data).digest() == digest,
                "APFS file tree node hash mismatch")
        expected |= 0x18
        if top:
            tree_base = root
    else:
        require((kind, subtype) == (2 if top else 3, 14), "invalid APFS file tree type")
    require(level <= 8 and (top or level + 1 == parent) and flags == expected and not offset
            and 0 < count * 8 <= length <= end - 56, "invalid APFS file tree node")
    entries = []
    for i in range(count):
        key, n, val, m = struct.unpack_from("<4H", data, 56 + 8 * i)
        start = 56 + length + key
        require(n >= 8 and start + n <= end - val and 0 < m <= val
                and (not level or m == (40 if digest is not None else 8)),
                "invalid APFS file tree offsets")
        packed, = struct.unpack_from("<Q", data, start)
        oid = packed & ((1 << 60) - 1)
        require(not entries or entries[-1][0] <= oid, "unsorted APFS file tree")
        entries.append((oid, packed >> 60, data[start + 8:start + n], data[end - val:end - val + m]))
    for i, (oid, kind, key, value) in enumerate(entries):
        if oid > target:
            break
        if level:
            if i + 1 == count or entries[i + 1][0] >= target:
                child, = struct.unpack_from("<Q", value)
                yield from records(fetch, (tree_base or 0) + child, target, level,
                                   digest=value[8:] if digest is not None else None, tree_base=tree_base)
        elif oid == target:
            yield kind, key, value


def inflate_resource(raw, size):
    """Type 4 uses a big-endian resource header and a little-endian zlib table."""
    require(0 < size <= 1 << 20 and len(raw) >= 264, "unexpected compressed file size")
    start, end, length, tail = struct.unpack_from(">4I", raw)
    require(start == 256 and end == start + length and end + tail == len(raw)
            and struct.unpack_from(">I", raw, start)[0] + 4 == length, "invalid resource fork")
    base = start + 4
    count, = struct.unpack_from("<I", raw, base)
    cursor = 4 + count * 8
    require(count == (size + CHUNK - 1) // CHUNK and base + cursor <= end, "invalid zlib table")
    output = bytearray()
    for i in range(count):
        offset, n = struct.unpack_from("<II", raw, base + 4 + 8 * i)
        require(offset == cursor and 0 < n <= end - base - cursor, "invalid compressed range")
        expected = min(CHUNK, size - len(output))
        decoder = zlib.decompressobj()
        piece = decoder.decompress(raw[base + cursor:base + cursor + n], expected + 1)
        # The original resource stores padding after each zlib stream. Only
        # bytes through its end marker contribute to the Mach-O file hash.
        require(len(piece) == expected and decoder.eof, "invalid compressed block")
        output.extend(piece)
        cursor += n
    require(base + cursor == end, "trailing compressed data")
    return output


def check_boot_files(fetch, read, root, hashes, verify_install=None):
    for path, filetype in (("/sbin/launchd", 2), ("/usr/lib/dyld", 7)):
        oid = 2
        for component in path[1:].split("/"):
            name = component.encode("ascii") + b"\0"
            match = [v for k, r, v in records(fetch, root, oid)
                     if k == 9 and r[4:] == name and struct.unpack_from("<I", r)[0] & 1023 == len(name)]
            require(len(match) == 1 and len(match[0]) >= 18, f"missing or ambiguous path: {path}")
            oid, = struct.unpack_from("<Q", match[0])
        attrs = {r[2:]: v for k, r, v in records(fetch, root, oid) if k == 4}
        attr = attrs.get(b"com.apple.decmpfs\0", b"")
        resource = attrs.get(b"com.apple.ResourceFork\0", b"")
        require(len(attr) == 20 and struct.unpack_from("<HH4sI", attr) == (2, 16, b"fpmc", 4)
                and len(resource) == 52 and struct.unpack_from("<HH", resource) == (1, 48),
                f"{path}: expected type 4 with a resource fork")
        size, = struct.unpack_from("<Q", attr, 12)
        stream, length = struct.unpack_from("<QQ", resource, 4)
        extents = [(r, v) for k, r, v in records(fetch, root, stream) if k == 8]
        require(len(extents) == 1 and extents[0][0] == bytes(8) and len(extents[0][1]) == 24,
                "expected one contiguous resource fork")
        span, block, crypto = struct.unpack("<3Q", extents[0][1])
        require(0 < length <= 1 << 20 and span == (length + BLOCK - 1) // BLOCK * BLOCK and not crypto,
                "invalid boot file extent")
        raw = b"".join(read(block + i) for i in range(span // BLOCK))
        data = inflate_resource(raw[:length], size)
        require(hashlib.sha256(data).hexdigest() == hashes[path]
                and struct.unpack_from("<4I", data) == (0xfeedfacf, 0x100000c, 0, filetype),
                f"{path}: unexpected ARM64 file")
        print(f"OK  {path}: decmpfs type 4, {size} bytes, ARM64 and SHA-256 verified offline")
        if verify_install is not None:
            verify_install(path, oid, stream, data)
