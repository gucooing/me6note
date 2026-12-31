"""Build the m1721 read-only transport from XNU's own C++ compile record.

Only the public IOStorageFamily headers are used on the build host. All import
addresses are checked against the private 20H392 cache in storage_prelink.py.
"""
import json
from pathlib import Path
import struct
import subprocess
import sys

DEVICE = Path(__file__).resolve().parents[1]
SLIDE = -0x1000000
FAMILY = "com.apple.iokit.IOStorageFamily"
HEADERS = "e45fbe30a7879e0b16e26dddb78538f1b00e0bff"

# Original (unslid) 20H392 addresses. Never call abstract D0/D1. Only the
# protected constructor, base destructor and non-overridden methods are linked.
TABLE = 0xfffffff006c6ff50
META = 0xfffffff007a091d0
CTOR = 0xfffffff0055cdd98
DTOR = 0xfffffff0055cddb8
INHERITED = {
    21: 0xfffffff0055cde30, 33: 0xfffffff0055cde88, 44: 0xfffffff0055cdf38,
    185: 0xfffffff0055ce050, 187: 0xfffffff0055ce068, 189: 0xfffffff0055ce08c,
}
PURE = {168, 169, 170, *range(172, 182), 184}
OWN = PURE | {0, 1, 7, 171, 182, 183, 186, 188}
METHODS = 190


def require(ok, message):
    if not ok:
        raise ValueError(message)


def symbols(data, image):
    at, = [off for cmd, off, size in image["commands"] if cmd == 2 and size == 24]
    start, count, strings, size = struct.unpack_from("<4I", data, at + 8)
    require(start + count * 16 <= len(data) and strings + size <= len(data), "bad symtab")
    names = data[strings:strings + size]
    result = []
    for i in range(count):
        index, kind, _, _, address = struct.unpack_from("<IBBHQ", data, start + i * 16)
        result.append((names[index:names.index(b"\0", index)].decode(), kind, address))
    return result


def imports(obj, image):
    syms = symbols(obj, image)
    table, = [va for name, _, va in syms if name == "__ZTV10M1721Block"]
    section, = [s for seg in image["segments"] for s in seg["sections"]
                if s["va"] <= table < s["va"] + s["size"]]
    offset, count = struct.unpack_from("<II", obj, section["command_offset"] + 56)
    slots = {}
    for i in range(count):
        at, word = struct.unpack_from("<II", obj, offset + i * 8)
        rel = section["va"] + at - table - 16
        if rel >= 0 and rel % 8 == 0 and word >> 24 == 0x0e:
            slots[rel // 8] = syms[word & 0xffffff][0]
    require(set(range(METHODS)) <= slots.keys() and METHODS not in slots,
            "expected 190 storage methods")
    bindings = {"__ZN20IOBlockStorageDeviceC2EPK11OSMetaClass": CTOR,
                "__ZN20IOBlockStorageDeviceD2Ev": DTOR,
                "__ZN20IOBlockStorageDevice10gMetaClassE": META,
                "__ZTV20IOBlockStorageDevice": TABLE}
    for i in range(METHODS):
        name = slots[i]
        require((i in OWN) == ("10M1721Block" in name) and "pure_virtual" not in name,
                f"unexpected override at {i}: {name}")
        require((i in INHERITED) == ("20IOBlockStorageDevice" in name),
                f"unexpected storage import at {i}: {name}")
        if i in INHERITED:
            bindings[name] = INHERITED[i]
    needed = {n for n, kind, _ in syms if kind == 1 and "20IOBlockStorageDevice" in n}
    require(needed <= bindings.keys(), f"unqualified storage imports: {needed - bindings.keys()}")
    return {n: bindings[n] + SLIDE for n in sorted(needed)}


def main():
    tree = Path.cwd()
    sys.path[:0] = [str(tree / "scripts"), str(tree / "kits/XnuPrelink")]
    from kernel_target import TRIPLE, check_object
    from native_prelink import macho
    root = tree / "build"
    headers = root / "storage-abi"
    require(json.loads((headers / "headers.json").read_text())["source_revision"] == HEADERS,
            "unexpected IOStorageFamily revision")
    recipe = root / "xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/iokit/DEVELOPMENT/IOPlatformExpert.cpo.json"
    record = json.loads(recipe.read_text().strip().rstrip(","))
    out = root / "m1721-block"
    out.mkdir(exist_ok=True)
    source = DEVICE / "drivers/M1721Block/M1721Block.cpp"
    obj = out / "M1721Block.o"
    args = record["arguments"]
    cmd = []
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in ("-o", "-MF", "-MJ", "-MT") or (arg == "-Xclang" and args[i+1].startswith("-W")):
            i += 1
        elif arg == record["file"]:
            cmd.append(str(source))
        elif not arg.startswith("-W") and arg not in ("-MD", "-MP", "-MMD"):
            cmd.append(arg)
        i += 1
    require(cmd.count(str(source)) == 1, "unexpected C++ recipe")
    cmd += ["-I", str(headers / "include"), "-I", str(tree / ".cache/xnu-work/osfmk"),
            "-I", str(DEVICE / "vendor/xnu-8796/bsd/dev"), "-o", str(obj)]
    subprocess.run(cmd, cwd=record["directory"], check=True)
    data = obj.read_bytes()
    check_object(data, "M1721Block")
    bindings = imports(data, macho(data))
    asm = out / "bindings.S"
    asm.write_text("".join(f".globl {n}\n.set {n}, {v:#x}\n" for n, v in bindings.items()))
    subprocess.run(["xcrun", "clang", "-target", TRIPLE, "-Wno-incompatible-sysroot",
                    "-c", asm, "-o", out / "bindings.o"], check=True)
    print(f"Checked {METHODS} transport methods, {len(bindings)} storage imports. Local prelink required.")


if __name__ == "__main__":
    main()
