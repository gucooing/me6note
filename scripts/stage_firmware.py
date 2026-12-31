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
    for name in ("MemoryMapLib", "ConfigurationMapLib"):
        inf = f"Library/{name}/{name}.inf"
        files[inf] = (template / inf).read_bytes()
        files[f"Library/{name}/{name}.c"] = (SRC / (name + ".c")).read_bytes()
    for rel in ("Include/DXE.inc", "Include/APRIORI.inc", "Include/RAW.inc", "whyred.fdf"):
        text = (template / rel).read_text(encoding="utf8")
        # No Xiaomi-specific DXE and no dynamic DRAM additions before map validation.
        original_lines = text.splitlines()
        console_drivers = {
            "  INF SiliciumPkg/Drivers/SimpleFbDxe/SimpleFbDxe.inf",
            "  INF EmbeddedPkg/SimpleTextInOutSerial/SimpleTextInOutSerial.inf",
            "  INF MdeModulePkg/Universal/PrintDxe/PrintDxe.inf",
            "  INF MdeModulePkg/Universal/Console/ConPlatformDxe/ConPlatformDxe.inf",
            "  INF MdeModulePkg/Universal/Console/ConSplitterDxe/ConSplitterDxe.inf",
            "  INF MdeModulePkg/Universal/Console/GraphicsConsoleDxe/GraphicsConsoleDxe.inf",
            "  INF MdeModulePkg/Universal/BdsDxe/BdsDxe.inf",
            "  INF DarwinBootPkg/Driver/DarwinBoot.inf",
            "  INF m1721Pkg/Drivers/M1721ProbeDxe/M1721ProbeDxe.inf",
        }
        lines = [line for line in original_lines
                 if "WhyredBootMemoryDxe" not in line and
                 (line not in console_drivers or rel != "Include/APRIORI.inc") and
                 ("UniXNURamDiskDxe" not in line or rel != "Include/DXE.inc") and
                 ("UniXNURamDiskDxe" not in line or rel != "Include/APRIORI.inc") and
                 (line not in console_drivers or rel != "Include/DXE.inc") and
                 not (line.lstrip().startswith("#") and "whyred" in line.lower())]
        if rel == "Include/DXE.inc":
            # DarwinBoot calls Print during its first validation. SimpleFb and
            # the console stack must already have installed ConOut/GOP.
            lines.extend([
                "  INF SiliciumPkg/Drivers/SimpleFbDxe/SimpleFbDxe.inf",
                "  INF EmbeddedPkg/SimpleTextInOutSerial/SimpleTextInOutSerial.inf",
                "  INF MdeModulePkg/Universal/PrintDxe/PrintDxe.inf",
                "  INF MdeModulePkg/Universal/Console/ConPlatformDxe/ConPlatformDxe.inf",
                "  INF MdeModulePkg/Universal/Console/ConSplitterDxe/ConSplitterDxe.inf",
                "  INF MdeModulePkg/Universal/Console/GraphicsConsoleDxe/GraphicsConsoleDxe.inf",
                "  INF DarwinBootPkg/Driver/DarwinBoot.inf",
                "  INF MdeModulePkg/Universal/BdsDxe/BdsDxe.inf",
            ])
        elif rel == "Include/APRIORI.inc":
            additions = [
                "  INF SiliciumPkg/Drivers/SimpleFbDxe/SimpleFbDxe.inf",
                "  INF EmbeddedPkg/SimpleTextInOutSerial/SimpleTextInOutSerial.inf",
                "  INF MdeModulePkg/Universal/PrintDxe/PrintDxe.inf",
                "  INF MdeModulePkg/Universal/Console/ConPlatformDxe/ConPlatformDxe.inf",
                "  INF MdeModulePkg/Universal/Console/ConSplitterDxe/ConSplitterDxe.inf",
                "  INF MdeModulePkg/Universal/Console/GraphicsConsoleDxe/GraphicsConsoleDxe.inf",
                "  INF UniXNUPkg/Driver/UniXNUDxe/UniXNUDxe.inf",
                "  INF DarwinBootPkg/Driver/DarwinBoot.inf",
            ]
            require(lines and lines[-1].strip() == "}", "APRIORI block drift")
            lines[-1:-1] = additions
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


def patch_ramdisk_pstore():
    """Leave a crash checkpoint in the m1721 ramoops page before mailbox access."""
    source = BASE / "package/UniXNUPkg/Driver/UniXNURamDiskDxe/UniXNURamDiskDxe.c"
    inf = BASE / "package/UniXNUPkg/Driver/UniXNURamDiskDxe/UniXNURamDiskDxe.inf"
    text = source.read_text(encoding="utf8")
    if "M1721PstoreMark" in text:
        return
    require('#include <Library/BaseMemoryLib.h>\n' in text and 'PublishInitrd (\n' in text,
            "UniXNURamDiskDxe source drift")
    text = text.replace('#include <Library/BaseMemoryLib.h>\n',
                        '#include <Library/BaseMemoryLib.h>\n#include <Library/CacheMaintenanceLib.h>\n', 1)
    helper = '''
STATIC VOID
M1721PstoreMark (
  IN UINT32 Stage,
  IN UINT64 Value0,
  IN UINT64 Value1
  )
{
  volatile UINT64 *Record = (volatile UINT64 *)(UINTN)0x9FF00000ULL;
  Record[0] = 0x4D31373255454649ULL; // M172UEFI
  Record[1] = Stage;
  Record[2] = Value0;
  Record[3] = Value1;
  Record[4] = 0xA70FF000ULL;
  Record[5] = 0;
  WriteBackInvalidateDataCacheRange ((VOID *)Record, 64);
}

'''
    text = text.replace('STATIC\nVOID\nPublishInitrd (\n', helper + 'STATIC\nVOID\nPublishInitrd (\n', 1)
    needle = '  CONST UINT64 *Mailbox = (CONST UINT64 *)(UINTN)0xA70FF000ULL;\n\n'
    require(text.count(needle) == 1, "mailbox declaration drift")
    text = text.replace(needle, needle +
                        '  M1721PstoreMark (0x10, (UINT64)(UINTN)Fdt, (UINT64)(UINTN)Mailbox);\n\n', 1)
    marker = '    DEBUG ((DEBUG_ERROR, "UNIXNURAMDISK: using embedded payload mailbox 0x%lx-0x%lx\\n", Start, End));\n'
    require(text.count(marker) == 1, "mailbox logging drift")
    text = text.replace(marker, marker + '    M1721PstoreMark (0x11, Start, End);\n', 1)
    source.write_text(text, encoding="utf8", newline="\n")
    inf_text = inf.read_text(encoding="utf8")
    require('  CacheMaintenanceLib\n' not in inf_text, "unexpected cache library entry")
    inf.write_text(inf_text.replace('  BaseMemoryLib\n', '  BaseMemoryLib\n  CacheMaintenanceLib\n', 1),
                   encoding="utf8", newline="\n")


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
        patch_ramdisk_pstore()
        stage(UEFI, UEFI)
