"""Construct a separate Meizu platform in a pinned UEFI checkout. No hardware I/O."""
from pathlib import Path
import argparse
import re
import subprocess
import tomllib

from check_board import ROOT, BOARD, require, reservations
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
    require(len(regions) == 18, "unexpected descriptor count")
    require(regions["Display Reserved"] == (0x90001000, 0x13ff000), "splash reservation")
    require(regions["ABOOT Tags/DTB"] == (0x43400000, 0x200000), "LK FDT location")
    require(regions["APCS_GIC2"] == (0xb000000, 0x3000), "GICv2 mapping")
    require(regions["Payload Mailbox"] == (0xA70FF000, 0x1000), "payload mailbox mapping")
    fd = config["uefi_fd"]
    require(regions["UEFI FD"] == (fd["base"], fd["size"]), "FD location")
    for k, v in config["boot_image"].items():
        require(BOARD["bootimg"]["image"][k] == v, f"boot header field {k}")
    print(f"OK  {len(regions)} nonoverlapping firmware regions, {len(holes)} fixed reservations")


def stage(source, output):
    template = source / "Platforms/Xiaomi/whyredPkg"
    pkg = output / "Platforms/Meizu/m1721Pkg"
    files = {"m1721.dsc": (SRC / "m1721.dsc").read_bytes()}
    files["Drivers/M1721ProbeDxe/M1721ProbeDxe.c"] = (SRC / "M1721ProbeDxe.c").read_bytes()
    files["Drivers/M1721ProbeDxe/M1721ProbeDxe.inf"] = (SRC / "M1721ProbeDxe.inf").read_bytes()
    for name in ("MemoryMapLib", "ConfigurationMapLib"):
        inf = f"Library/{name}/{name}.inf"
        files[inf] = (template / inf).read_bytes()
        files[f"Library/{name}/{name}.c"] = (SRC / (name + ".c")).read_bytes()
    for rel in ("Include/DXE.inc", "Include/APRIORI.inc", "Include/RAW.inc", "whyred.fdf"):
        text = (template / rel).read_text(encoding="utf8")
        # No Xiaomi-specific DXE and no dynamic DRAM additions before map validation.
        lines = [line for line in text.splitlines()
                 if "WhyredBootMemoryDxe" not in line and
                 not (line.lstrip().startswith("#") and "whyred" in line.lower())]
        if rel == "Include/DXE.inc":
            lines.append("  INF m1721Pkg/Drivers/M1721ProbeDxe/M1721ProbeDxe.inf")
        require(not any("whyredPkg/" in line for line in lines), "unexpected donor dependency")
        files[rel.replace("whyred", "m1721")] = ("\n".join(lines) + "\n").encode()
    for name, data in files.items():
        target = pkg / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    config = output / "Resources/Configs/m1721.toml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_bytes((SRC / "m1721.toml").read_bytes())
    print("Staged m1721Pkg in", output)


def patch_watchdog(source):
    """Disable the MSM8953 APCS watchdog before any long SEC/PrePi work."""
    path = source / "Silicon/Silicium/SiliciumPkg/Sec/Sec.c"
    text = path.read_text(encoding="utf8")
    if "M1721DisableWatchdog" in text:
        return
    marker = '#include <Library/IoLib.h>\n'
    require(text.count(marker) == 0, "unexpected IoLib include in SEC")
    require('#include <Library/HobLib.h>\n' in text, "SEC source drift")
    text = text.replace('#include <Library/HobLib.h>\n', '#include <Library/HobLib.h>\n' + marker, 1)
    needle = 'STATIC\nVOID\nSecMain (VOID)\n{\n'
    require(text.count(needle) == 1, "SEC entry drift")
    text = text.replace(needle, '''STATIC VOID
M1721DisableWatchdog (VOID)
{
  // MSM8953 APCS WDT0. lk2nd leaves this running while a long DXE image
  // relocates and decompresses. Disable it before serial or framebuffer work.
  *(volatile UINT32 *)(UINTN)0x0B017008 = 0;
  *(volatile UINT32 *)(UINTN)0x0B017004 = 1;
  *(volatile UINT32 *)(UINTN)0x0B017000 = 1;
}

STATIC
VOID
SecMain (VOID)
{
  M1721DisableWatchdog ();
''', 1)
    path.write_text(text, encoding="utf8", newline="\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fetch", action="store_true")
    parser.add_argument("--check-only", action="store_true")
    args = parser.parse_args()
    check_layout()
    if args.fetch:
        fetch(UEFI, URL, REVISION)
    if not args.check_only:
        head = subprocess.check_output(["git", "-C", UEFI, "rev-parse", "HEAD"], text=True).strip()
        require(head == REVISION, "wrong UEFI revision")
        patch_watchdog(UEFI)
        stage(UEFI, UEFI)
