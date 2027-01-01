"""Read-only 20H392 CodeDirectory and trust cache consistency checks.

Compare original code slots and CDHashes to the pinned IPSW. This neither
verifies a device ticket nor changes the executable, trust cache or kernel.
"""
import hashlib
import struct

from root_volumes import require


def trust_hashes(archive, identity, *, cryptex):
    manifest = identity["Manifest"]
    if cryptex:
        disk, key, tag, size = "Cryptex1,SystemOS", "Cryptex1,SystemTrustCache", b"trcs", 1511
    else:
        disk, key, tag, size = "OS", "StaticTrustCache", b"trst", 66145
    item = manifest[key]
    path = item["Info"]["Path"]
    require(path == "Firmware/" + manifest[disk]["Info"]["Path"] + ".trustcache"
            and archive.getinfo(path).file_size == size, f"wrong {key} component")
    data = archive.read(path)
    # The pinned IM4P members use two- and three-byte big-endian DER lengths.
    width = 2 if cryptex else 3
    inner = b"\x16\x04IM4P\x16\x04" + tag + b"\x16\x011"
    start = len(inner) + 2 * (2 + width)
    prefix = (bytes((0x30, 0x80 + width)) + (size - 2 - width).to_bytes(width, "big") + inner
              + bytes((4, 0x80 + width)) + (size - start).to_bytes(width, "big"))
    require(hashlib.sha384(data).digest() == item["Digest"] and data.startswith(prefix),
            f"wrong {key} digest or type")
    return parse_trust_hashes(data[start:])


def parse_trust_hashes(data):
    # EXTERNAL_HEADERS/TrustCache/RawTypes.h, TrustCacheModule2_t.
    require(len(data) >= 24, "short trust cache")
    version, uid, count = struct.unpack_from("<I16sI", data)
    require(version == 2 and uid != bytes(16) and count > 0 and len(data) == 24 + 24 * count,
            "invalid v2 trust cache")
    result = set()
    prev = b""
    for cdhash, alg, _, _, reserved in struct.iter_unpack("<20s4B", data[24:]):
        require(cdhash > prev and not reserved and alg in (1, 2), "bad trust cache entry")
        prev = cdhash
        if alg == 2:
            result.add(cdhash)
    return result


def check_code_slots(signature, limit, shift, hashes, trust):
    """Check one SHA-256 primary CodeDirectory and every ordinary code slot."""
    require(len(signature) >= 12, "short embedded signature")
    magic, length, count = struct.unpack_from(">3I", signature)
    require(magic == 0xfade0cc0 and 0 < count <= 5 and 12 + 8 * count <= length <= len(signature),
            "bad signature index")
    entries = list(struct.iter_unpack(">II", signature[12:12 + 8 * count]))
    require(len({key for key, _ in entries}) == count and entries[0] == (0, 12 + 8 * count),
            "missing or ambiguous primary CodeDirectory")
    at = entries[0][1]
    require(at + 88 <= length, "short CodeDirectory")
    magic, size, version, flags, table, name, special, slots, span, width, alg, platform, log = \
        struct.unpack_from(">9I4B", signature, at)
    require((magic, version, flags, width, alg, platform, log) == (0xfade0c02, 0x20400, 2, 32, 2, 0, shift)
            and shift in (12, 14) and at + size <= length and 88 <= name < table - 32 * special
            and signature[at+40:at+64] == bytes(24) and table + slots * width == size
            and 0 < limit == span and slots == (limit + (1 << shift) - 1) >> shift,
            "unexpected CodeDirectory layout or page size")
    cd = signature[at:at+size]
    require(hashlib.sha256(cd).digest()[:20] in trust, "CDHash missing from matching trust cache")
    require(cd[table:] == hashes, "CodeDirectory code slot mismatch")
    return slots


def check_macho(data, trust):
    """Locate LC_CODE_SIGNATURE in the two uncompressed boot executables."""
    require(len(data) >= 32 and data[:4] == b"\xcf\xfa\xed\xfe", "short ARM64 Mach-O")
    count, size = struct.unpack_from("<II", data, 16)
    at, end = 32, 32 + size
    require(end <= len(data) and 0 < count <= size // 8, "invalid load command table")
    signature = None
    segments = []
    for _ in range(count):
        require(at + 8 <= end, "short load command")
        kind, n = struct.unpack_from("<II", data, at)
        require(n % 8 == 0 and 8 <= n <= end - at, "invalid load command")
        if kind == 0x19:  # LC_SEGMENT_64
            require(n >= 72, "short segment command")
            vm, span, offset, length = struct.unpack_from("<4Q", data, at + 24)
            require((vm | span | offset) % 16384 == 0 and 0 < span and vm + span < 1 << 64
                    and length <= span and offset + length <= len(data)
                    and (not segments or vm >= segments[-1]), "bad 16 KiB executable mapping")
            segments.append(vm + span)
        elif kind == 0x1d:
            require(n == 16 and signature is None, "invalid LC_CODE_SIGNATURE")
            signature = struct.unpack_from("<II", data, at + 8)
        at += n
    require(at == end and signature and segments, "missing LC_CODE_SIGNATURE or segments")
    limit, length = signature
    require(end <= limit and limit + length == len(data), "invalid Mach-O signature range")
    # The last code slot ends at codeLimit, unlike the installer's padded block.
    slots = b"".join(hashlib.sha256(data[i:min(i + 4096, limit)]).digest()
                     for i in range(0, limit, 4096))
    return check_code_slots(data[limit:], limit, 12, slots, trust)
