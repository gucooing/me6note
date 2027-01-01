"""Build a device-specific ADT from two staged Android files. Never flash or reboot."""
import argparse
import hashlib
from pathlib import Path
import secrets
import struct
import subprocess
import sys
import zipfile

from check_board import (BOARD, OS, ROOT, check_android, check_handoff, darwin_adt, decode_adt,
                         require, restore_identity)
from disk_maps import DISKS, PART_START, PART_SECTORS, check_disk_properties, disk_properties, parse_fiemap
from apfs_seal import check_images

BUILD = OS["ipsw"]["build"]
DEST = f"/data/local/tmp/m1721-ios-{BUILD}"
FOLDER = ROOT / ".local/volumes" / BUILD
SPECS = OS["verification"]
OUT = ROOT / "out"


def adb(serial, *args, timeout=45):
    command = ["adb"]
    if serial:
        command += ["-s", serial]
    result = subprocess.run([*command, *args], capture_output=True, timeout=timeout)
    require(result.returncode == 0, "ADB operation failed: " + result.stderr.decode(errors="replace")[-240:])
    return result.stdout.decode(errors="replace").replace("\r", "").strip()


def devices(live):
    serials = [r.split()[0] for r in adb(None, "devices", "-l").splitlines()
               if "device:m1721" in r and r.split()[1] == "device"]
    require(len(serials) == 1 and serials[0].encode() in live, "expected one m1721 matching live.dtb")
    serial = serials[0]
    require(adb(serial, "shell", "getprop ro.product.device; getprop sys.boot_completed") == "m1721\n1",
            "Android on m1721 is not ready")
    part = "/sys/class/block/mmcblk0p55"
    data = adb(serial, "shell", f"su -c 'cat {part}/start {part}/size /sys/class/block/mmcblk0/size'")
    require(data.split() == list(map(str, [PART_START, PART_SECTORS, BOARD["m1721"]["emmc_sectors"]])),
            "unexpected p55 geometry")
    mount = adb(serial, "shell", "grep ' /data ' /proc/mounts")
    require(len(mount.splitlines()) == 1 and mount.split()[1:3] == ["/data", "ext4"],
            "expected ext4 userdata")
    return serial


def verify_file(serial, path, expected):
    result = adb(serial, "shell", f"sha256sum {path}", timeout=480)
    require(result.split()[:1] == [expected], f"device hash mismatch for {Path(path).name}")


def ramoops_console(serial):
    """Only expose the console subrange when the running Android layout matches."""
    keys = "mem_address mem_size record_size console_size ftrace_size pmsg_size ecc mem_type"
    text = adb(serial, "shell", f"su -c 'cd /sys/module/ramoops/parameters && cat {keys}'")
    values = tuple(int(v, 0) for v in text.split())
    require(values == (0x9ff00000, 0x100000, 4096, 0x80000, 4096, 32768, 0, 0),
            "unsupported Android ramoops geometry")
    base, size, record, console, trace, pmsg, _, _ = values
    start = base + (size - console - trace - pmsg) // record * record
    tag = secrets.randbits(32)
    print(f"RAM console  0x{start:x}, {console} bytes, log tag {tag:08x}")
    return struct.pack("<3I", start, console, tag)


def stage(serial):
    # No replacement of existing files, even if their size or digest differs.
    command = "df -k /data/local/tmp"
    free = int(adb(serial, "shell", command).splitlines()[-1].split()[3]) * 1024
    require(free > sum(SPECS[n]["sectors"] * 512 for n in DISKS) + (2 << 30), "low userdata space")
    for name in DISKS:
        with (FOLDER / (name + ".raw")).open("rb") as f:
            require(hashlib.file_digest(f, "sha256").hexdigest() == SPECS[name]["sha256"], "bad input image")
    adb(serial, "shell", f"umask 077 && mkdir {DEST}")
    for name in DISKS:
        filename = name + ".raw"
        path = f"{DEST}/{filename}"
        tmp = path + ".partial"
        print(f"Staging {filename} in {DEST}", flush=True)
        adb(serial, "push", "-Z", str(FOLDER / filename), tmp, timeout=1500)
        adb(serial, "shell", "sync", timeout=120)
        verify_file(serial, tmp, SPECS[name]["sha256"])
        adb(serial, "shell", f"chmod 400 {tmp} && mv -n {tmp} {path} && test ! -e {tmp} && sync", timeout=120)
        print(f"OK  {filename} device SHA-256", flush=True)


def device_map(serial, full):
    helper = OUT / "m1721_fiemap"
    subprocess.run(["zig", "cc", "-target", "aarch64-linux-musl", "-static", "-Os", "-Wall", "-Wextra",
                    "-Werror", ROOT / "scripts/m1721_fiemap.c", "-o", helper], check=True)
    digest = hashlib.sha256(helper.read_bytes()).hexdigest()
    remote = f"{DEST}/map-{digest[:12]}"
    adb(serial, "shell", f"test -d {DEST} && test ! -L {DEST}")
    if adb(serial, "shell", f"if [ -e {remote} ]; then echo present; fi") != "present":
        adb(serial, "shell", f"test ! -L {remote}")
        adb(serial, "push", str(helper), remote)
        adb(serial, "shell", f"chmod 500 {remote}")
    adb(serial, "shell", f"test ! -L {remote}")
    verify_file(serial, remote, digest)
    command = f"su -c 'cd {DEST} && {remote}"
    output = adb(serial, "shell", command + (" --full'" if full else "'"), timeout=900)
    maps = parse_fiemap(output, SPECS)
    if full:
        require(maps == parse_fiemap(adb(serial, "shell", command + "'"), SPECS),
                "file extents changed during verification")
    return maps


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--ipsw", type=Path, default=ROOT / ".local/ipsw" / OS["ipsw"]["url"].split("/")[-1],
                     help="20H392 restore archive containing the OS volume root hash")
    cli.add_argument("--stage", action="store_true", help="copy both images to a new Android directory first")
    cli.add_argument("--full", action="store_true", help="compare every byte, including slow device reads")
    cli.add_argument("--ramoops", action="store_true",
                     help="mirror the console to reserved RAM and request PSCI reset if advertised")
    pages = cli.add_mutually_exclusive_group()
    pages.add_argument("--vm-16k", dest="vm_16k", action="store_true", default=True,
                       help="use 16 KiB VM pages over 4 KiB translation granules (default)")
    pages.add_argument("--vm-4k", dest="vm_16k", action="store_false",
                       help="diagnose a native 4 KiB VM boot, incompatible with 16 KiB cache code slots")
    args = cli.parse_args()
    sys.path.insert(0, str(ROOT / ".local/ref/UniXNU/scripts"))
    from unixnu import devicetree as fdt
    from unixnu.profiles import merge

    dtb = OUT / "m1721.dtb"
    hardware = fdt.read_fdt(dtb.read_bytes())
    live = (ROOT / ".local/capture/live.dtb").read_bytes()
    check_android(hardware, fdt.read_fdt(live), fdt, live=True)
    raw = fdt.generate(dtb, merge(OS, BOARD), unique_chip_id="00000001")
    with zipfile.ZipFile(args.ipsw) as archive:
        blob, _ = check_images(archive, restore_identity(archive), FOLDER)
    serial = devices(live)
    if args.stage:
        stage(serial)
    elif args.full:
        for name in DISKS:
            verify_file(serial, f"{DEST}/{name}.raw", SPECS[name]["sha256"])
    maps = device_map(serial, args.full or args.stage)
    props = disk_properties(maps, SPECS, FOLDER)
    props["system-volume-auth-blob"] = blob
    if args.vm_16k:
        props["m1721-vm-page-size"] = struct.pack("<I", 16384)
        print("VM  16 KiB software pages, 4 KiB translation granules")
    if args.ramoops:
        props["m1721-ramoops-console"] = ramoops_console(serial)
    data = darwin_adt(raw, fdt, props)
    tree = decode_adt(data)
    check_handoff(hardware, tree, fdt)
    require(check_disk_properties(tree["/device-tree/chosen"], SPECS) == maps, "ADT map readback failed")
    require(len(data) <= 16 << 20, "ADT exceeds DarwinBoot limit")
    target = OUT / "m1721-test.adt"
    temp = target.with_suffix(".new")
    temp.write_bytes(data)
    temp.replace(target)
    for name in DISKS:
        print(f"OK  {name}: {len(maps[name])} runs, {SPECS[name]['sectors']} sectors")
    print(f"OK  {target.name}: {len(data)} bytes, fresh m1721 mapping, no reboot")


if __name__ == "__main__":
    main()
