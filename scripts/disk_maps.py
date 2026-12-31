"""Binary /chosen maps for the two m1721 storage images. All LBAs are relative to p55."""
import hashlib
import struct

from root_volumes import require

PART_START = 12189696
PART_SECTORS = 48881631
DISKS = {"OS": "m1721-os-map", "SystemOS": "m1721-systemos-map"}
CHUNK = 256  # sectors
HEADER = struct.Struct("<4I")
EXTENT = struct.Struct("<3I")


def validate_extents(maps, specs):
    """Require exact coverage in file order and no overlapping physical sectors."""
    occupied = []
    for name in DISKS:
        entries = maps[name]
        require(1 <= len(entries) <= 4096, f"{name}: invalid extent count")
        pos = 0
        for logical, physical, length in entries:
            require(logical == pos and pos % 8 == 0, f"{name}: hole or unaligned extent")
            require(physical > 0 and physical % 8 == 0 and length > 0 and
                    physical + length <= PART_SECTORS, f"{name}: outside userdata or unaligned")
            occupied.append((physical, physical + length))
            pos += length
        require(pos == specs[name]["sectors"], f"{name}: incorrect sector count")
    occupied.sort()
    require(all(a[1] <= b[0] for a, b in zip(occupied, occupied[1:])), "overlapping physical extents")


def parse_fiemap(output, specs):
    rows = output.strip().splitlines()
    require(rows and rows.pop() == "OK", "incomplete device map")
    maps = {name: [] for name in DISKS}
    for row in rows:
        filename, logical, physical, length = row.split()
        name = filename.removesuffix(".raw")
        require(name in maps and filename == name + ".raw", "unexpected file in map")
        maps[name].append((int(logical), int(physical), int(length)))
    validate_extents(maps, specs)
    # ext4 splits physically contiguous files at 128 MiB boundaries.
    for name, entries in maps.items():
        merged = []
        for entry in entries:
            if merged and merged[-1][1] + merged[-1][2] == entry[1]:
                a, b, n = merged[-1]
                merged[-1] = a, b, n + entry[2]
            else:
                merged.append(entry)
        maps[name] = merged
    return maps


def hash_table(path, spec):
    cache = path.with_suffix(".chunks")
    if cache.is_file():
        table = cache.read_bytes()
        if hashlib.sha256(table).hexdigest() == spec["table_sha256"]:
            return table
    digest = hashlib.sha256()
    table = bytearray()
    require(path.stat().st_size == spec["sectors"] * 512, f"{path.name}: incorrect size")
    with path.open("rb") as source:
        for piece in iter(lambda: source.read(512 * CHUNK), b""):
            digest.update(piece)
            table.extend(hashlib.sha256(piece).digest())
    require(digest.hexdigest() == spec["sha256"] and
            hashlib.sha256(table).hexdigest() == spec["table_sha256"], f"{path.name}: disk hash mismatch")
    cache.write_bytes(table)
    return bytes(table)


def disk_properties(maps, specs, folder):
    validate_extents(maps, specs)
    props = {}
    for name, key in DISKS.items():
        entries = maps[name]
        header = HEADER.pack(1, specs[name]["sectors"], CHUNK, len(entries))
        extents = b"".join(EXTENT.pack(*e) for e in entries)
        props[key] = header + extents + hash_table(folder / (name + ".raw"), specs[name])
    return props


def check_disk_properties(chosen, specs):
    if not any(key in chosen for key in DISKS.values()):
        return
    maps = {}
    for name, key in DISKS.items():
        blob = chosen.get(key, b"")
        require(len(blob) >= HEADER.size, f"missing or truncated {key}")
        version, sectors, chunk, count = HEADER.unpack_from(blob)
        offset = HEADER.size + count * EXTENT.size
        require((version, sectors, chunk) == (1, specs[name]["sectors"], CHUNK) and
                1 <= count <= 4096 and len(blob) == offset + ((sectors + CHUNK - 1) // CHUNK) * 32,
                f"bad {key} header")
        require(hashlib.sha256(blob[offset:]).hexdigest() == specs[name]["table_sha256"],
                f"{name}: incorrect chunk hashes")
        maps[name] = list(EXTENT.iter_unpack(blob[HEADER.size:offset]))
    validate_extents(maps, specs)
    return maps
