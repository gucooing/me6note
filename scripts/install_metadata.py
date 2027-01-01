"""Compare the D20AP boot files to Apple's original installation metadata.

The checks cover the uncompressed bytes described by the installer. They do
not install a snapshot, certify a volume or make any trust decision for XNU.
"""
import hashlib
import re
import struct

from root_volumes import require

PAGE = 16384


def unpack_metadata(archive, identity):
    import lzfse

    manifest = identity["Manifest"]
    item = manifest["Ap,SystemVolumeCanonicalMetadata"]
    name = item["Info"]["Path"]
    require(name == "Firmware/" + manifest["OS"]["Info"]["Path"] + ".mtree"
            and archive.getinfo(name).file_size == 21908239, "wrong OS metadata member")
    data = archive.read(name)
    require(hashlib.sha384(data).digest() == item["Digest"] and
            data[:2] == b"\x30\x84" and int.from_bytes(data[2:6], "big") == len(data) - 6 and
            data[6:23] == b"\x16\x04IM4P\x16\x04msys\x16\x010\x04\x84" and
            int.from_bytes(data[23:27], "big") == len(data) - 27 and data[27:31] == b"pbze"
            and struct.unpack_from(">Q", data, 31)[0] == 4 << 20, "wrong msys payload")
    pos = 39
    plain = bytearray()
    while pos < len(data):
        require(pos + 16 <= len(data), "short pbze header")
        size, length = struct.unpack_from(">QQ", data, pos)
        pos += 16
        require(0 < length <= size <= 4 << 20 and pos + length <= len(data)
                and len(plain) + size <= 91898049 and data[pos:pos+4] == b"bvx2", "invalid pbze chunk")
        part = lzfse.decompress(data[pos:pos+length])
        require(len(part) == size, "short msys chunk")
        plain.extend(part)
        pos += length
    require(len(plain) == 91898049, "short OS install archive")
    # Fixed AA01 layout in this build: directory header, then two regular files.
    require(plain[:6] == b"AA01F\0", "missing AA01 root directory")
    pos = 70
    members = []
    for member in (b"digest.db", b"mtree.txt"):
        header = plain[pos:pos+87]
        require(len(header) == 87 and header.startswith(b"AA01W\0TYP1FPATP\x09\0" + member)
                and header[-8:-4] == b"DATB", "unexpected msys member")
        length, = struct.unpack_from("<I", header, 83)
        pos += 87
        require(0 < length <= len(plain) - pos, "invalid AA01 member size")
        members.append(plain[pos:pos+length])
        pos += length
    require(pos == len(plain), "extra msys data")
    return members


def install_ids(text, path):
    folder, _, name = path.encode("ascii").rpartition(b"/")
    label = b"\n# ." + folder + b"\n"
    start = text.find(label)
    require(start >= 0, f"missing install directory: {path}")
    end = text.find(b"\n# ", start + len(label))
    require(end > start, "truncated mtree directory")
    block = text[start:end].replace(b"\\\n", b" ")
    rows = re.findall(rb"^ +" + re.escape(name) +
                      rb" +xattrsdigest=authapfs\.(\d+) +inode=(\d+) siblingid=0 nxattr=2$", block, re.M)
    require(len(rows) == 1, f"missing or ambiguous install entry: {path}")
    stream, inode = rows[0]
    return int(inode), int(stream)


def digest_records(db, streams):
    """Read fixed 16-byte keys on the DB 1.85 B-tree's leaf pages."""
    require(len(db) >= PAGE * 2 and len(db) % PAGE == 0 and
            struct.unpack_from("<III", db) == (0x53162, 3, PAGE), "bad mtree digest database")
    result = {key: {} for key in streams}
    for pos in range(PAGE, len(db), PAGE):
        number, _, _, flags, low, high = struct.unpack_from("<4IHH", db, pos)
        require(number == pos // PAGE and flags in (1, 2) and 20 <= low <= high <= PAGE
                and low % 2 == 0, "invalid digest page")
        if flags != 2:
            continue
        # This exact database packs its 61-byte entries into 64-byte slots.
        # Check the slot table as a whole, including streams we don't request.
        slots = [at for at, in struct.iter_unpack("<H", memoryview(db)[pos+20:pos+low])]
        require(high % 64 == 0 and sorted(slots) == list(range(high, PAGE, 64)),
                "invalid digest slots")
        for at in slots:
            key, size, flag, stream, offset, blocks, length = struct.unpack_from("<IIBQQHB", db, pos+at)
            require((key, size, flag, length) == (16, 36, 0, 32) and 1 <= blocks <= 4,
                    "invalid digest record")
            # Offsets with nonzero low bits are not logical file chunks.
            if stream in result and offset % PAGE == 0:
                require(offset not in result[stream], "duplicate install digest")
                result[stream][offset] = (blocks * 4096, db[pos+at+28:pos+at+60])
    return result


def check_chunks(data, expected):
    require(data and len(expected) == (len(data) + PAGE - 1) // PAGE, "incomplete install digests")
    for offset in range(0, len(data), PAGE):
        part = data[offset:offset+PAGE]
        padded = part.ljust((len(part) + 4095) & ~4095, b"\0")
        require(expected.get(offset) == (len(padded), hashlib.sha256(padded).digest()),
                f"OS install digest mismatch at {offset:#x}")


def boot_verifier(archive, identity, paths):
    db, text = unpack_metadata(archive, identity)
    ids = {path: install_ids(text, path) for path in paths}
    hashes = digest_records(db, [stream for inode, stream in ids.values()])

    def check(path, inode, stream, data):
        require(ids[path] == (inode, stream), f"mtree inode or stream mismatch for {path}")
        check_chunks(data, hashes[stream])
        print(f"OK  {path}: mtree inode, resource stream and {len(hashes[stream])} install digests match")
    return check
