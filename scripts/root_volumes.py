"""Read the verified 20H392 OS disk and its single APFS System volume."""
import hashlib
from pathlib import Path
import plistlib
import struct
import tempfile
import uuid


def require(condition, message):
    if not condition:
        raise ValueError(message)


def volume_blob(archive, identity, verification, *, cryptex=False):
    """Read one 20H392 root hash, checking its disk, IM4P type and digest."""
    manifest = identity["Manifest"]
    tag = "Cryptex1," if cryptex else ""
    item = manifest[tag + "SystemVolume"]
    path = item["Info"]["Path"]
    disk = "Cryptex1,SystemOS" if cryptex else "OS"
    require(path == "Firmware/" + manifest[disk]["Info"]["Path"] + ".root_hash",
            f"SystemVolume does not belong to the {disk} disk")
    # Fixed DER envelope of this pinned build. Exclude the IM4P wrapper.
    kind = b"cssy" if cryptex else b"isys"
    prefix = b"\x30\x81\xe2\x16\x04IM4P\x16\x04" + kind + b"\x16\x010\x04\x81\xd0"
    require(archive.getinfo(path).file_size == len(prefix) + 208, "wrong SystemVolume size")
    data = archive.read(path)
    require(data.startswith(prefix) and hashlib.sha384(data).digest() == item["Digest"],
            "SystemVolume IM4P mismatch")
    blob = data[len(prefix):]
    check_system_blob(blob, verification, cryptex=cryptex)
    return blob


def check_system_blob(blob, verification, *, cryptex=False):
    key = "cryptex_volume_sha256" if cryptex else "system_volume_sha256"
    require(len(blob) == 208 and hashlib.sha256(blob).hexdigest() == verification[key],
            f"wrong 20H392 volume payload for {key}")


def apfs_size(header, extent):
    require(len(header) >= 48 and header[32:36] == b"NXSB", "missing APFS container header")
    block, count = struct.unpack_from("<IQ", header, 36)
    require(block == 4096 and count > 0 and block * count == extent, "APFS extent mismatch")
    return extent


class OsDisk:
    """The OS member is UDIF, including both copies of the GPT."""

    def __init__(self, disk):
        self.disk = disk
        end = disk.seek(-512, 2)
        trailer = disk.read(512)
        require(trailer[:4] == b"koly", "missing OS UDIF trailer")
        offset, size = struct.unpack_from(">QQ", trailer, 216)
        require(0 < size <= 16 << 20 and offset + size <= end, "invalid UDIF block list")
        disk.seek(offset)
        tables = plistlib.loads(disk.read(size))["resource-fork"]["blkx"]
        fork, = struct.unpack_from(">Q", trailer, 24)
        self.size = struct.unpack_from(">Q", trailer, 492)[0] * 512
        self.chunks = []
        self.apfs = None
        for item in tables:
            table = item["Data"]
            require(table[:4] == b"mish" and len(table) >= 244, "invalid partition map")
            first, sectors, base = struct.unpack_from(">QQQ", table, 8)
            if item["Name"] == "Apple_APFS":
                require(self.apfs is None, "multiple OS containers")
                self.apfs = first * 512, sectors * 512
            count, = struct.unpack_from(">I", table, 200)
            require(204 + 40 * count <= len(table), "incomplete block list")
            for i in range(count):
                kind, start, length, at, stored = struct.unpack_from(">I4x4Q", table, 204 + 40 * i)
                if kind == 0xffffffff:
                    break
                at += base + fork
                require(kind in (1, 2, 0x80000007) and 0 < length <= sectors - start and
                        at + stored <= offset and (stored == 0) == (kind == 2) and
                        (kind != 1 or stored == length * 512), "unsupported OS chunk")
                self.chunks.append(((first + start) * 512, length * 512, kind, at, stored))
        self.chunks.sort()
        pos = 0
        for start, length, *_ in self.chunks:
            require(start == pos, "non-contiguous OS chunks")
            pos += length
        require(self.apfs and pos == self.size, "incomplete OS disk")

    def decode(self, chunk):
        _, length, kind, at, stored = chunk
        if kind == 2:
            return bytes(length)
        self.disk.seek(at)
        raw = self.disk.read(stored)
        require(len(raw) == stored, "truncated OS chunk")
        if kind == 0x80000007:
            import lzfse
            data = lzfse.decompress(raw)
        else:
            data = raw
        require(len(data) == length, "incorrect OS chunk length")
        return data

    def block(self, number):
        base, extent = self.apfs
        where = number * 4096
        require(0 <= where <= extent - 4096, "APFS object outside OS container")
        for chunk in self.chunks:
            start, length = chunk[:2]
            local = base + where - start
            if 0 <= local <= length - 4096:
                return self.decode(chunk)[local:local + 4096]
        raise ValueError("missing APFS metadata block")


def volume_superblock(read_block, extent, *, nx=None):
    """Resolve the single volume from block zero or a specified 20H392 checkpoint."""
    if nx is None:
        nx = read_block(0)
    apfs_size(nx, extent)
    xid, = struct.unpack_from("<Q", nx, 16)
    omap, = struct.unpack_from("<Q", nx, 160)
    oid, = struct.unpack_from("<Q", nx, 184)
    obj = read_block(omap)
    require(oid and struct.unpack_from("<H", obj, 24)[0] == 11, "invalid APFS object map")
    tree = read_block(struct.unpack_from("<Q", obj, 48)[0])
    flags, level, keys, toc, length = struct.unpack_from("<HHIHH", tree, 32)
    # Root, leaf, fixed-size key/value pairs. Values precede the 40-byte btree_info.
    require((flags, level, keys, toc) == (7, 0, 1, 0) and 4 <= length <= 3968,
            "unexpected D20AP object map layout")
    key, value = struct.unpack_from("<HH", tree, 56)
    require(56 + length + key + 16 <= 4056 - value and value >= 16, "invalid object map offsets")
    entry, version = struct.unpack_from("<QQ", tree, 56 + length + key)
    state, size, location = struct.unpack_from("<IIQ", tree, 4056 - value)
    require(entry == oid and 0 < version <= xid and state == 0 and size == 4096,
            "invalid APFS volume mapping")
    volume = read_block(location)
    require(volume[32:36] == b"APSB" and struct.unpack_from("<QQ", volume, 8) == (oid, version),
            "invalid APFS volume")
    return volume


def system_uuid(read_block, extent):
    volume = volume_superblock(read_block, extent)
    require(struct.unpack_from("<H", volume, 964)[0] == 1, "not the APFS System volume")
    return str(uuid.UUID(bytes=volume[240:256])).upper()


def save_disk(path, blocks, spec):
    written = 0
    digest = hashlib.sha256()
    with path.open("xb") as target:
        for block in blocks:
            written += target.write(block)
            digest.update(block)
    require(written == spec["sectors"] * 512 and digest.hexdigest() == spec["sha256"],
            f"unexpected expanded disk: {path.name}")
    with path.open("rb") as stored:
        require(hashlib.file_digest(stored, "sha256").digest() == digest.digest(),
                f"readback failed: {path.name}")
    print(f"OK  {path.name}: {written} bytes, SHA256 {digest.hexdigest()}", flush=True)
    return digest.hexdigest()


def check_system_volumes(archive, files, profile, output=None):
    """Only called after the IPSW and manifest hashes have been checked."""
    with archive.open(files["OS"]) as source, archive.open(files["Cryptex1,SystemOS"]) as cryptex:
        disk = OsDisk(source)
        _, size = disk.apfs
        volume = system_uuid(disk.block, size)
        require(volume == profile["payload"]["adt"]["root_match_volume_uuid"],
                "root-matching differs from OS volume UUID")
        other = apfs_size(cryptex.read(4096), archive.getinfo(files["Cryptex1,SystemOS"]).file_size)
        specs = profile["verification"]
        require(disk.size == specs["OS"]["sectors"] * 512 and
                other == specs["SystemOS"]["sectors"] * 512, "incorrect raw disk sizes")
        print(f"OK  OS {size >> 20} MiB, SystemOS {other >> 20} MiB, APFS System UUID {volume}", flush=True)
        if output is None:
            return
        require(not output.exists(), f"keeping existing disk images at {output}")
        output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
            folder = Path(tmp) / "disks"
            folder.mkdir()
            os_hash = save_disk(folder / "OS.raw", map(disk.decode, disk.chunks), specs["OS"])
            cryptex.seek(0)
            sys_hash = save_disk(folder / "SystemOS.raw", iter(lambda: cryptex.read(8 << 20), b""),
                                 specs["SystemOS"])
            (folder / "SHA256SUMS").write_text(f"{os_hash}  OS.raw\n{sys_hash}  SystemOS.raw\n",
                                               encoding="ascii", newline="\n")
            folder.rename(output)
