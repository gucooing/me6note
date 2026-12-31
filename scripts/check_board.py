"""Offline m1721 hardware checks. No access to adb, fastboot or block devices."""
import argparse
import hashlib
from pathlib import Path
import plistlib
import shutil
import struct
import subprocess
import sys
import tomllib
import zipfile
import zlib

ROOT = Path(__file__).resolve().parents[1]
BOARD = tomllib.loads((ROOT / "board.toml").read_text(encoding="utf8"))
PROFILE = ROOT / "os-profiles" / BOARD["board"]["os_profile"] / "profile.toml"
OS = tomllib.loads(PROFILE.read_text(encoding="utf8"))


def require(condition, message):
    if not condition:
        raise ValueError(message)


def decode_adt(data):
    """Read a flattened Apple tree independently of the UniXNU writer."""
    nodes = {}

    def take(offset, parent):
        count, children = struct.unpack_from("<II", data, offset)
        offset += 8
        properties = {}
        for _ in range(count):
            key, length = struct.unpack_from("<32sI", data, offset)
            offset += 36
            length &= 0xffffff  # top byte contains flags on stock trees
            key = key.rstrip(b"\0").decode()
            require(key not in properties, f"duplicate ADT property {key}")
            require(offset + length <= len(data), f"short ADT property {key}")
            properties[key] = data[offset:offset + length]
            offset += (length + 3) & ~3
        name = properties["name"].rstrip(b"\0").decode()
        path = parent + "/" + name
        require(path not in nodes, f"duplicate ADT node {path}")
        nodes[path] = properties
        for _ in range(children):
            offset = take(offset, path)
        return offset

    require(take(0, "") == len(data), "unexpected ADT tail")
    return nodes


def darwin_adt(data, fdt):
    """Publish FDT interrupt handles under the key Darwin 22 indexes in AddPHandle."""
    nodes = decode_adt(data)
    children = {path: [] for path in nodes}
    for path, props in nodes.items():
        parent = path.rsplit("/", 1)[0]
        if parent:
            children[parent].append(path)
        if "interrupt-controller" in props and "phandle" in props:
            props.setdefault("AAPL,phandle", props["phandle"])

    def encode(path):
        props = [(key, value) for key, value in nodes[path].items() if key != "name"]
        return fdt.node(path.rsplit("/", 1)[1], props, [encode(c) for c in children[path]])

    return encode("/device-tree")


def check_interrupts(adt):
    # IODTFindInterruptParent looks up the little-endian handle in the table
    # built by AddPHandle. m1721 has direct controllers, no interrupt-map.
    providers = {}
    for path, props in adt.items():
        if "interrupt-controller" not in props:
            continue
        handle = props.get("AAPL,phandle", b"")
        require(len(handle) == 4 and any(handle) and handle == props.get("phandle"),
                f"{path}: missing or inconsistent AAPL,phandle")
        require(handle not in providers, f"{path}: duplicate interrupt handle")
        cells = props.get("#interrupt-cells", b"")
        require(len(cells) == 4 and any(cells), f"{path}: invalid #interrupt-cells")
        providers[handle] = 4 * int.from_bytes(cells, "little")
    for path, props in adt.items():
        if "interrupts" in props:
            width = providers.get(props.get("interrupt-parent"))
            require(width, f"{path}: unresolved IOKit interrupt-parent")
            require(props["interrupts"] and len(props["interrupts"]) % width == 0,
                    f"{path}: incomplete interrupt specifier")


def node(root, path):
    for name in path.strip("/").split("/"):
        matches = [n for n in root.children if n.name == name]
        require(len(matches) == 1, f"missing or ambiguous FDT path {path}")
        root = matches[0]
    return root


def reservations(tree, fdt):
    # Zero-address Android pools get allocated dynamically and are not fixed holes.
    return sorted((base, size) for n in node(tree, "reserved-memory").children
                  for base, size in fdt.registers(n) if base and size)


def check_handoff(hw, adt, fdt):
    top = "/device-tree"
    require(adt[top]["model"] == b"iPhone10,1\0", "unexpected Apple model")
    require(adt[top]["compatible"].startswith(b"D20AP\0"), "wrong device class")
    chosen = adt[top + "/chosen"]
    require(chosen.get("unique-chip-id") == struct.pack("<Q", 1) and
            chosen.get("chip-id") == struct.pack("<I", OS["ipsw"]["chip_id"]),
            "expected the test identity for IOKit platform UUID generation")
    base, size = fdt.registers(node(hw, "memory@40000000"))[0]
    require((base, size) == (0x40000000, 3 << 30), "not the 3 GiB m1721")
    require(chosen["dram-base"] == struct.pack("<Q", base) and
            chosen["dram-size"] == struct.pack("<Q", size), "DRAM translation failed")
    require(top + "/chosen/memory-map" in adt, "missing XNU memory map node")
    require(len(chosen["random-seed"]) >= 64 and any(chosen["random-seed"][:64]),
            "XNU requires 64 bytes of boot entropy")
    require(chosen["darwinboot-memory-size"] == struct.pack("<Q", 256 << 20),
            "unexpected ADT memory window")
    previous = base
    slots = reservations(hw, fdt)
    require(len(slots) == 7, "fixed reservation count changed")
    for address, length in slots:
        require(previous <= address < address + length <= base + size, "invalid reserved range")
        previous = address + length
    fb = node(hw, "chosen/framebuffer@90001000")
    addr, count = fdt.registers(fb)[0]
    require((addr, fb.scalar("width"), fb.scalar("height"), fb.scalar("stride")) ==
            (0x90001000, 1080, 1920, 3240) and fb.strings("format") == ["r8g8b8"],
            "LK scanout differs from the measured MDP5 configuration")
    require(count == fb.scalar("stride") * fb.scalar("height") and
            any(a <= addr and addr + count <= a + n for a, n in slots), "scanout not reserved")
    for i, mpidr in enumerate([0, 1, 2, 3, 256, 257, 258, 259]):
        cpu = adt[f"{top}/cpus/cpu{i}"]
        require(cpu["reg"] == struct.pack("<I", mpidr), f"cpu{i} affinity")
        require(cpu["device_type"] == b"cpu\0" and
                cpu["state"] == (b"running\0" if i == 0 else b"waiting\0"), f"cpu{i} state")
        require(cpu["timebase-frequency"] == struct.pack("<I", 19200000), "timer clock")
    require(adt[top + "/psci"]["method"] == b"smc\0", "wrong PSCI conduit")
    check_interrupts(adt)
    io = top + "/arm-io"
    child, start, span = struct.unpack("<QQQ", adt[io]["ranges"])
    require(child == 0 and start != 0, "XNU requires a nonzero arm-io physical base")
    for name, first_reg in {"intc": 0xb000000, "sdcc1": 0x7824900, "qup3": 0x78b7000,
                            "uart": 0x78af000, "tlmm": 0x1000000, "mdss": 0x1a00000}.items():
        device = adt[io + "/" + name]
        pairs = list(struct.iter_unpack("<QQ", device["reg"]))
        require(all(child <= a < a + n <= child + span for a, n in pairs), name + " bus range")
        require(start + pairs[0][0] - child == first_reg, name + " physical address")
        if name == "intc":
            require(device["compatible"].startswith(b"arm,gic-400\0"), "expected GICv2")
            require(device["#interrupt-cells"] == struct.pack("<I", 3), "GICv2 interrupt width")
            require([(a + start - child, n) for a, n in pairs] ==
                    [(0xb000000, 4096), (0xb002000, 4096)], "GICD/GICC mismatch")
    timer = adt[io + "/timer"]
    require(timer["interrupt-parent"] == adt[io + "/intc"]["AAPL,phandle"], "timer interrupt parent")
    require(timer["interrupts"] == struct.pack("<12I", *node(hw, "timer").cells("interrupts")),
            "timer IRQ conversion")


def check_android(hw, android, fdt, *, live):
    for key in ("qcom,msm-id", "qcom,board-id"):
        require(android.cells(key) == hw.cells(key), key)
    if live:
        banks = fdt.registers(node(android, "memory"))
        require(banks == [(0x40000000, 1 << 30), (0x80000000, 2 << 30)], "RAM variant")
        bootargs = node(android, "chosen").strings("bootargs")[0]
        require(BOARD["m1721"]["panel"] in bootargs, "another active LCD panel")
    require(reservations(android, fdt) == reservations(hw, fdt), "reserved memory changed")
    for cpu in node(hw, "cpus").children:
        source = node(android, "cpus/" + cpu.name)
        require(source.cells("reg") == cpu.cells("reg"), cpu.name + " MPIDR")
        require(source.strings("enable-method") == ["psci"], cpu.name + " enable-method")
    require(node(android, "psci").strings("method") == ["smc"], "PSCI")
    checks = [
        ("soc/timer", "timer", ["interrupts", "clock-frequency"]),
        ("soc/qcom,mdss_mdp@1a00000", "soc@0/display@1a00000", ["reg", "interrupts"]),
        ("soc/qcom,mdss_mdp@1a00000/" + BOARD["m1721"]["panel"], "soc@0/display@1a00000/panel",
         ["qcom,mdss-dsi-panel-width", "qcom,mdss-dsi-panel-height", "qcom,mdss-dsi-panel-framerate"]),
        ("soc/i2c@78b7000/focaltech@38", "soc@0/i2c@78b7000/touchscreen@38",
         ["reg", "interrupts", "focaltech,display-coords", "focaltech,max-touch-number"]),
    ]
    for unit in ("sdhci@7824900", "serial@78af000", "i2c@78b7000", "pinctrl@1000000",
                 "interrupt-controller@b000000"):
        checks.append(("soc/" + unit, "soc@0/" + unit,
                       ["reg"] if unit.startswith("interrupt-controller") else ["reg", "interrupts"]))
    for src, dst, keys in checks:
        for key in keys:
            require(node(android, src).properties[key] == node(hw, dst).properties[key],
                    f"{src} {key}")
    for src, dst, key in [
        ("soc/gpio_keys/home", "gpio-keys/home", "gpios"),
        ("soc/gpio_keys/vol_up", "gpio-keys/vol-up", "gpios"),
        *[("soc/i2c@78b7000/focaltech@38", "soc@0/i2c@78b7000/touchscreen@38", key)
          for key in ("focaltech,reset-gpio", "focaltech,irq-gpio")],
    ]:
        actual, proposed = node(android, src).cells(key), node(hw, dst).cells(key)
        require(actual[0] == node(android, "soc/pinctrl@1000000").scalar("phandle") and
                proposed[0] == node(hw, "soc@0/pinctrl@1000000").scalar("phandle") and
                actual[1:] == proposed[1:], f"{src} {key}")


def boot_dtb(raw):
    require(len(raw) == BOARD["m1721"]["boot_bytes"], "expected 32 MiB boot partition")
    require(raw.startswith(b"ANDROID!"), "expected Android boot image at offset 0")
    spec = BOARD["bootimg"]["image"]
    length, kernel, ramlen, ram, _, _, tags, page, version = struct.unpack_from("<9I", raw, 8)
    for value, field in [(kernel, "kernel_offset"), (ram, "ramdisk_offset"), (tags, "tags_offset")]:
        require(value == spec["base"] + spec[field], field)
    require((page, version) == (spec["pagesize"], spec["header_version"]), "boot format")
    require(page + ((length + page - 1) // page * page) + ramlen <= len(raw), "image overflow")
    gz = zlib.decompressobj(31)
    image = gz.decompress(raw[page:page + length], 128 << 20)
    require(gz.eof and image[56:60] == b"ARM\x64", "expected gzip ARM64 Image")
    tail = gz.unused_data
    require(tail.startswith(b"\xd0\x0d\xfe\xed") and
            struct.unpack_from(">I", tail, 4)[0] == len(tail), "expected one appended DTB")
    return tail


def apfs_size(header, extent):
    """Match the APFS superblock to the container, excluding any outer GPT."""
    require(len(header) >= 48 and header[32:36] == b"NXSB", "missing APFS container header")
    block, count = struct.unpack_from("<IQ", header, 36)
    require(block == 4096 and count > 0 and block * count == extent, "APFS extent mismatch")
    return extent


def check_system_volumes(archive, files):
    """Read the two 20H392 container headers directly from the verified IPSW."""
    import lzfse
    # OS is a UDIF with an Apple_APFS partition. Its first chunk is LZFSE.
    with archive.open(files["OS"]) as disk:
        end = disk.seek(-512, 2)
        trailer = disk.read(512)
        require(trailer[:4] == b"koly", "missing OS UDIF trailer")
        offset, size = struct.unpack_from(">QQ", trailer, 216)
        require(0 < size <= 16 << 20 and offset + size <= end, "invalid UDIF block list")
        disk.seek(offset)
        chunks = plistlib.loads(disk.read(size))["resource-fork"]["blkx"]
        part, = [item["Data"] for item in chunks if item["Name"] == "Apple_APFS"]
        require(part[:4] == b"mish" and len(part) >= 244, "invalid APFS partition map")
        sectors, base = struct.unpack_from(">QQ", part, 16)
        kind, start, length, at, stored = struct.unpack_from(">I4x4Q", part, 204)
        at += base + struct.unpack_from(">Q", trailer, 24)[0]
        require(kind == 0x80000007 and start == 0 and 0 < length <= sectors and
                stored > 0 and at + stored <= offset, "unexpected first OS chunk")
        disk.seek(at)
        chunk = lzfse.decompress(disk.read(stored))
        require(len(chunk) == length * 512, "incorrect first OS chunk length")
        system = apfs_size(chunk, sectors * 512)
    # SystemOS starts with the APFS container itself.
    target = archive.getinfo(files["Cryptex1,SystemOS"])
    with archive.open(target) as disk:
        cryptex = apfs_size(disk.read(4096), target.file_size)
    print(f"OK  APFS containers: OS {system >> 20} MiB, SystemOS {cryptex >> 20} MiB")


def check_ipsw(path, adt, compare_apple):
    spec, verify = OS["ipsw"], OS["verification"]
    require(path.stat().st_size == verify["ipsw_bytes"], "wrong IPSW length")
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    require(digest == verify["ipsw_sha256"], "IPSW checksum mismatch")
    with zipfile.ZipFile(path) as archive:
        raw = archive.read("BuildManifest.plist")
        require(hashlib.sha256(raw).hexdigest() == verify["manifest_sha256"], "manifest digest")
        manifest = plistlib.loads(raw)
        require(spec["product"] in manifest["SupportedProductTypes"] and
                manifest["ProductVersion"] == spec["version"] and
                manifest["ProductBuildVersion"] == spec["build"], "unexpected build")
        identities = [i for i in manifest["BuildIdentities"]
                      if i["Info"]["DeviceClass"] == spec["device_class"]
                      and i["Info"]["RestoreBehavior"] == "Erase"
                      and int(i["ApBoardID"], 0) == spec["board_id"]
                      and int(i["ApChipID"], 0) == spec["chip_id"]]
        require(len(identities) == 1, "expected one D20AP restore identity")
        files = {k: identities[0]["Manifest"][k]["Info"]["Path"] for k in spec["fetch"]}
        for name in files.values():
            require(archive.getinfo(name).file_size > 0, name)
        if compare_apple:
            import lzfse
            data = archive.read(files["DeviceTree"])
            # This exact, checksum-verified build uses LZFSE for its IM4P DeviceTree.
            stock = decode_adt(lzfse.decompress(data[data.index(b"bvx2"):]))
            for section in ("root", "product", "buttons"):
                key = "/device-tree" + ("" if section == "root" else "/" + section)
                for properties in OS["adt"][section].values():
                    for field in properties:
                        a, b = adt[key][field], stock[key][field]
                        require(a.startswith(b) if field == "compatible" else a == b, key + "/" + field)
            print("OK  D20AP model, product and button properties match Apple DT")
            check_system_volumes(archive, files)
    print("OK  verified iPhone10,1 16.7.16 (20H392) IPSW and manifest")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--unixnu", type=Path, default=ROOT / ".local/ref/UniXNU")
    parser.add_argument("--dtc", default=shutil.which("dtc") or ROOT / ".local/tools/ucrt64/bin/dtc.exe")
    parser.add_argument("--live", type=Path, help="live /sys/firmware/fdt file")
    parser.add_argument("--boot", type=Path, help="raw boot partition saved locally")
    parser.add_argument("--ipsw", type=Path)
    parser.add_argument("--compare-apple", action="store_true", help="requires --ipsw and lzfse")
    args = parser.parse_args()
    require(not args.compare_apple or args.ipsw, "--compare-apple requires --ipsw")
    scripts = args.unixnu.resolve() / "scripts"
    require((scripts / "unixnu/devicetree.py").is_file(), "pass --unixnu pointing at UniXNU")
    sys.path.insert(0, str(scripts))
    from unixnu import devicetree as fdt
    from unixnu.profiles import merge
    out = ROOT / "out"
    out.mkdir(exist_ok=True)
    dtb, adt = out / "m1721.dtb", out / "m1721-test.adt"
    dts = BOARD["device_tree"]["source"].removeprefix("device:")
    result = subprocess.run([args.dtc, "-I", "dts", "-O", "dtb", "-o", dtb, ROOT / dts],
                            capture_output=True, text=True)
    require(result.returncode == 0 and not result.stderr, "dtc: " + result.stderr)
    data = darwin_adt(fdt.generate(dtb, merge(OS, BOARD), unique_chip_id="00000001"), fdt)
    hw = fdt.read_fdt(dtb.read_bytes())
    tree = decode_adt(data)
    check_handoff(hw, tree, fdt)
    adt.write_bytes(data)
    print(f"ADT: {adt} ({len(data)} bytes), IOKit interrupt parents resolved")
    print("OK  DTB -> test ADT, 8 MPIDRs, DRAM span, GICv2, timer, 6 MMIO devices")
    if args.live:
        check_android(hw, fdt.read_fdt(args.live.read_bytes()), fdt, live=True)
        print("OK  live FDT including RAM banks, fixed reservations, panel, GPIO and QUP3")
    if args.boot:
        check_android(hw, fdt.read_fdt(boot_dtb(args.boot.read_bytes())), fdt, live=False)
        print("OK  32 MiB Android boot v0, 2048-byte pages, appended DTB")
    if args.ipsw:
        check_ipsw(args.ipsw, tree, args.compare_apple)
    print("Host checks only. No firmware image or kernel boot.")


if __name__ == "__main__":
    main()
