"""Build a temporary boot control image. Never connect to a device or flash."""
import argparse
from pathlib import Path
import secrets
import struct
from check_board import ROOT, boot_dtb, require


def marked_image(raw, marker):
    boot_dtb(raw)
    kernel, _, ramdisk, _, second, _, _, page = struct.unpack_from("<8I", raw, 8)
    require(second == 0 and page == 2048, "unexpected boot layout")
    end = page + sum((n + page - 1) // page * page for n in (kernel, ramdisk))
    require(not raw[end:].strip(b"\0"), "unexpected tail after ramdisk")
    require(not raw[608:page].strip(b"\0"), "extended command line or header")
    command = raw[64:576].rstrip(b"\0")
    require(b"\0" not in command and b"m1721probe" not in command, "unexpected cmdline")
    require(len(marker) == 12 and all(c in "0123456789abcdef" for c in marker), "invalid marker")
    command += b" androidboot.m1721probe=" + marker.encode("ascii")
    require(len(command) < 512, "cmdline overflow")
    image = raw[:64] + command.ljust(512, b"\0") + raw[576:end]
    require(image[page:] == raw[page:end], "payload changed")
    return image


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("boot", type=Path, help="unmodified 32 MiB m1721 Android boot partition")
    args = cli.parse_args()
    token = secrets.token_hex(6)
    img = marked_image(args.boot.read_bytes(), token)
    folder = ROOT / "out"
    folder.mkdir(exist_ok=True)
    target = folder / "m1721-ram-probe.img"
    target.write_bytes(img)
    print(f"Android control image: {target} ({len(img)} bytes)")
    print(f"Expected ro.boot.m1721probe: {token}")
