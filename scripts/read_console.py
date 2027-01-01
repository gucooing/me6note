"""Read the tagged XNU console after the m1721 returns to Android."""
import argparse
from pathlib import Path
import struct
import sys

from check_board import ROOT, decode_adt, require
from map_storage import adb, devices


def console_marker(region):
    require(len(region) == 12 and struct.unpack_from("<II", region) == (0x9ff77000, 0x80000),
            "use the ADT from a --ramoops build")
    tag, = struct.unpack_from("<I", region, 8)
    return f"m1721: XNU ramoops {tag:08x} online"


def extract_log(text, region):
    marker = console_marker(region)
    pos = text.rfind(marker)
    require(pos >= 0, f"no matching console record for {marker}")
    # A partial boot must never acquire a different boot's panic or reset.
    text = text[pos:]
    end = text.find("m1721: XNU ramoops ", len(marker))
    if end >= 0:
        text = text[:end]
    before, reboot, _ = text.partition("MACH Reboot")
    return (before + reboot).strip()


def reset_info(messages):
    """Keep the primary PMIC's reasons. SID2 reports the secondary power rail."""
    prefixes = ("PMIC@SID0 Power-on reason: ", "PMIC@SID0: Power-off reason: ")
    lines = []
    for line in messages.splitlines():
        for prefix in prefixes:
            if prefix in line:
                lines.append(line[line.index(prefix):].strip())
    return "\n".join(lines)


def read_reset_info(serial):
    try:
        data = adb(serial, "shell", """su -c 'dmesg | grep -F "PMIC@SID0" | grep -F "reason:"'""",
                   timeout=15)
    except (OSError, ValueError):
        return ""
    return reset_info(data)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--adt", type=Path, default=ROOT / "out/m1721-test.adt",
                     help="ADT used for the temporary boot, before or after packaging")
    args = cli.parse_args()
    chosen = decode_adt(args.adt.read_bytes())["/device-tree/chosen"]
    region = chosen.get("m1721-ramoops-console", b"")
    marker = console_marker(region)
    serial = devices((ROOT / ".local/capture/live.dtb").read_bytes())
    # These describe the current Android boot, which may be later than the
    # XNU run in DropBox. Do not insert them into the tagged kernel log.
    reset = read_reset_info(serial)
    if reset:
        print("Current Android boot:", reset, sep="\n", file=sys.stderr)
    # Android may already have archived the last kernel message. Filter on
    # the device so unrelated Android records stay on the phone.
    select = f'sed -n "/{marker}/,/MACH Reboot/p"'
    live = "/sys/fs/pstore/console-ramoops-0"
    text = adb(serial, "shell", f"su -c 'if [ -r {live} ]; then {select} {live}; fi'", timeout=15)
    if marker not in text:
        pattern = "/data/system/dropbox/SYSTEM_LAST_KMSG@*.txt"
        text = adb(serial, "shell", f"""su -c 'for log in {pattern} {pattern}.gz; do
            [ -f "$log" ] || continue
            case "$log" in *.gz) gzip -dc "$log" ;; *) cat "$log" ;; esac | {select}
        done; true'""", timeout=20)
    print(extract_log(text, region))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as err:
        sys.exit(f"m1721 console: {err}")
