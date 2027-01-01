"""Construct a separate Meizu platform in a pinned UEFI checkout. No hardware I/O."""
from pathlib import Path
import argparse
import re
import subprocess
import tomllib

from check_board import ROOT, BOARD, DARWIN_POOL, DARWIN_SIZE, require, reservations
from verify_port import REF, BASE, fetch

REVISION = "79be2addd3087ae1ea44edb1e3e7739789cf2486"
URL = "https://github.com/N1709/uefi-whyred.git"
UEFI = REF / "uefi-whyred"
SRC = ROOT / "firmware"


def check_layout():
    import sys
    sys.path.insert(0, str(BASE / "scripts"))
    from unixnu import devicetree as fdt
    hw = fdt.read_fdt((ROOT / "out/m1721.dtb").read_bytes())
    holes = reservations(hw, fdt)
    regions = {}
    text = (SRC / "MemoryMapLib.c").read_text(encoding="utf8")
    for name, start, length, kind in re.findall(
            r'\{"([^"]+)",\s*(0x\w+),\s*(0x\w+),\s*(AddMem|AddDev),', text):
        addr, size = int(start, 0), int(length, 0)
        end = addr + size
        require(addr % 4096 == size % 4096 == 0 and size > 0, "unaligned memory region")
        require(name not in regions, "duplicate region")
        for earlier, (a, n) in regions.items():
            require(a + n <= addr or end <= a, f"overlap {earlier} / {name}")
        if kind == "AddMem":
            require(0x40000000 <= addr < end <= 1 << 32, f"{name} outside DRAM")
            for a, n in holes:
                if name == "Display Reserved" and (a, n) == (addr, size):
                    continue
                require(a + n <= addr or end <= a, f"{name} overlaps reserved memory")
        else:
            require(end <= 0x40000000, "MMIO in DRAM")
        regions[name] = (addr, size)
    config = tomllib.loads((SRC / "m1721.toml").read_text(encoding="utf8"))
    require(len(regions) == 21, "unexpected descriptor count")
    require(regions["Display Reserved"] == (0x90001000, 0x13ff000), "splash reservation")
    require(regions["ABOOT Tags/DTB"] == (0x43400000, 0x200000), "LK FDT location")
    require(regions["APCS_GIC2"] == (0xb000000, 0x3000), "GICv2 mapping")
    require(regions["Boot shim"] == (0x40080000, 0x400000), "shim mapping")
    require(regions["Payload FAT"] == (0x40480000, 0x400000), "read-only disk")
    require(regions["Android Image"] == (0x40880000, 0x2b80000), "Linux fallback")
    require(regions["Initrd Payload"] == (0x43600000, 0x200000), "Android ramdisk")
    require(regions["Darwin Memory"] == DARWIN_POOL, "Darwin memory pool")
    require(DARWIN_SIZE == 1280 << 20 and sum(DARWIN_POOL) == 1 << 32, "Darwin window")
    require(0x90001000 + 3240 * 1920 <= 0x90600000 and
            0x90600000 + 4320 * 1920 <= 0x91400000, "shadow overlaps scanout or leaves splash")
    fd = config["uefi_fd"]
    require(regions["UEFI FD"] == (fd["base"], fd["size"]), "FD location")
    for k, v in config["boot_image"].items():
        require(BOARD["bootimg"]["image"][k] == v, f"boot header field {k}")
    print(f"OK  {len(regions)} nonoverlapping firmware regions, {len(holes)} fixed reservations")


def check_modules():
    def modules(path):
        return re.findall(r"^\s*INF\s+(\S+)", (SRC / path).read_text(encoding="utf8"), re.M)

    volume = modules("m1721.fdf") + modules("Include/DXE.inc")
    order = modules("Include/APRIORI.inc")
    require(len(volume) == len(set(volume)), "duplicate firmware module")
    require(len(order) == len(set(order)) and set(order) <= set(volume), "invalid dispatch list")
    require(not any("BdsDxe/" in path for path in volume), "multiple BDS providers")
    for name in ("DiskIoDxe", "EnglishDxe", "Fat", "SimpleFbDxe", "ConSplitterDxe", "DarwinBoot"):
        require(any(path.endswith("/" + name + ".inf") for path in order), f"missing {name}")
    require(order[-1] == "DarwinBootPkg/Driver/DarwinBoot.inf", "dispatch order")
    print("OK  single m1721 BDS, DiskIo, FAT, GOP and console")


def stage(output):
    # EDK II uses a platform directory in its workspace. Only copy device
    # inputs. UniXNU resolves drivers/DarwinBoot directly from this repository.
    pkg = output / "Platforms/Meizu/m1721Pkg"
    files = ["m1721.dsc", "m1721.fdf", "Include/DXE.inc", "Include/APRIORI.inc"]
    for name in files:
        target = pkg / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((SRC / name).read_bytes())
    for lib in ("MemoryMapLib", "ConfigurationMapLib"):
        folder = pkg / "Library" / lib
        folder.mkdir(parents=True, exist_ok=True)
        for ext in (".c", ".inf"):
            (folder / (lib + ext)).write_bytes((SRC / (lib + ext)).read_bytes())
    config = output / "Resources/Configs/m1721.toml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_bytes((SRC / "m1721.toml").read_bytes())
    print("Staged m1721Pkg in", output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fetch", action="store_true")
    parser.add_argument("--check-only", action="store_true")
    args = parser.parse_args()
    check_layout()
    check_modules()
    if args.fetch:
        fetch(UEFI, URL, REVISION)
    if not args.check_only:
        head = subprocess.check_output(["git", "-C", UEFI, "rev-parse", "HEAD"], text=True).strip()
        require(head == REVISION, "wrong UEFI revision")
        stage(UEFI)
