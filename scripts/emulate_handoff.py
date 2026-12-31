"""CI test of all wrapper variants without Android or iOS binaries."""
from handoff import ROOT, EMPTY, KEY, STRIPE, emulate, require
import subprocess


def main():
    out = ROOT / "out"
    out.mkdir(exist_ok=True)
    for mode in ("handoff", "display", "stripe"):
        obj = out / (mode + "-ci.o")
        binary = obj.with_suffix(".bin")
        flags, marker = [], EMPTY
        if mode != "handoff":
            flags.append("-DSAMPLE_MDP5")
            marker += b"-" + EMPTY
        if mode == "stripe":
            flags.append("-DTEST_STRIPE")
            marker += STRIPE
        subprocess.run(["zig", "cc", "-target", "aarch64-freestanding-none", *flags,
                        "-c", ROOT / "probe/handoff.S", "-o", obj], check=True)
        subprocess.run(["zig", "objcopy", "-O", "binary", "-j", ".text", obj, binary], check=True)
        code = binary.read_bytes()
        require(code.endswith(KEY + marker), "placeholder mismatch")
        emulate(code, marker)


if __name__ == "__main__":
    main()
