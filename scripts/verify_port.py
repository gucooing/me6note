"""Run the host-side checks from a local, revision-pinned checkout. No USB access."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tomllib

from check_board import ROOT, OS, require

REF = ROOT / ".local/ref"
BASE = REF / "UniXNU"
SOC = REF / "UniXNU-msm8953-common"
KERNEL = ROOT / "vendor/xnu-8796"
KERNEL_REVISION = "1b191cb58250d0705d8a51287127505aa4bc0789"
UNIXNU = "061e9f2b7545d7fbe5771ced7fb11b8daef902b6"
PY = [sys.executable, "-X", "utf8"]


def run(*args, env=None, capture=False):
    proc = subprocess.run(args, cwd=ROOT, stdout=subprocess.PIPE if capture else None,
                          env=env, check=True, encoding="utf-8")
    return proc.stdout if capture else None


def fetch(repo, remote, revision):
    if not (repo / ".git").exists():
        require(not repo.exists(), f"refusing to initialize {repo} over existing files")
        run("git", "init", "-q", repo)
        run("git", "-C", repo, "remote", "add", "origin", remote)
    if not (repo / ".git/HEAD").is_file():
        raise ValueError(f"check {repo} manually")
    head = subprocess.run(["git", "-C", repo, "rev-parse", "--verify", "--quiet", "HEAD"],
                          stdout=subprocess.PIPE, encoding="utf-8")
    if head.returncode:
        run("git", "-C", repo, "fetch", "--depth", "1", remote, revision)
        run("git", "-C", repo, "checkout", "--detach", revision)
    else:
        require(head.stdout.strip() == revision, f"{repo} already has a different checkout")


def check_vendored_kernel():
    require(KERNEL.is_dir(), f"missing vendored XNU source: {KERNEL}")
    marker = KERNEL / ".unixnu-revision"
    require(marker.read_text(encoding="utf8").strip() == KERNEL_REVISION,
            "vendored XNU revision mismatch")
    require(not (KERNEL / ".git").exists(), "vendor/xnu-8796 must be part of the device repository")
    # Windows checkouts do not expose POSIX execute bits. UniXNU checks out
    # this Git tree on the build host, where make invokes these files directly.
    scripts = ("bsd/sys/make_posix_availability.sh", "bsd/sys/make_symbol_aliasing.sh",
               "bsd/kern/makesyscalls.sh", "bsd/vfs/vnode_if.sh", "config/newvers.pl",
               "san/tools/validate_blacklist.sh", "tools/xcrun_cache.sh")
    entries = run("git", "-C", KERNEL, "ls-files", "--stage", "--", *scripts, capture=True)
    executable = {line.split("\t", 1)[1] for line in entries.splitlines() if line.startswith("100755 ")}
    missing = sorted(set(scripts) - executable)
    require(not missing, f"XNU build tools missing Git execute bits: {missing}")
    require((KERNEL / "bsd/kern/source_pthread_bootstrap.c").is_file(),
            "missing pthread registration source")
    # The public XNU tree makes start.s, exception vectors and pmap optional.
    # Missing groups can otherwise go unnoticed until the last link step.
    master = (KERNEL / "config/MASTER.arm64.bcm2837").read_text(encoding="utf8")
    base = next(line for line in master.splitlines() if line.lstrip("# ").startswith("KERNEL_BASE "))
    require({"nos_arm_asm", "nos_arm_pmap", "config_pmap_ppl"} <= set(base.split()),
            "m1721 is missing the public ARM64 machine layer")
    flag = "-enable-trivial-auto-var-init-zero-knowing-it-will-be-removed-from-clang"
    require(flag not in (KERNEL / "makedefs/MakeInc.def").read_text(encoding="utf8"),
            "vendored XNU still contains the removed clang flag")
    print(f"OK  vendored XNU {KERNEL_REVISION[:12]} with in-tree platform changes")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--fetch", action="store_true", help="download only the pinned source checkouts")
    cli.add_argument("--dtc", type=Path)
    cli.add_argument("--device-files", action="store_true", help="use .local/capture files and test the three wrappers")
    cli.add_argument("--ipsw", type=Path, help="verify IPSW, manifest and Apple DT (requires lzfse)")
    opt = cli.parse_args()
    feeds = {s["name"]: s for s in tomllib.loads((ROOT / "feeds.toml").read_text(encoding="utf-8"))["source"]}
    require(feeds["xnu"]["commit"] == OS["os"]["xnu_revision"], "XNU revision mismatch")
    sources = [
        (BASE, "https://github.com/UniXNU/UniXNU.git", UNIXNU),
        (SOC, feeds["msm8953"]["git"], feeds["msm8953"]["commit"])
    ]
    check_vendored_kernel()
    if opt.fetch:
        REF.mkdir(exist_ok=True, parents=True)
        for source in sources:
            fetch(*source)
        run("git", "-C", BASE, "submodule", "update", "--init", "--depth", "1", "--",
            "drivers/ArmDTPlatform",
            "drivers/GopFramebuffer", "kits/XnuPrelink")
    for repo, _, commit in sources:
        require((repo / ".git").exists(), f"missing {repo}, use --fetch")
        rev = run("git", "-C", repo, "rev-parse", "HEAD", capture=True).strip()
        require(rev == commit, f"different revision in {repo}")
    run(*PY, "-m", "unittest", "discover", "-s", "tests")
    (ROOT / "out").mkdir(exist_ok=True)
    run("zig", "c++", "-target", "aarch64-freestanding-none", "-ffreestanding", "-fno-exceptions",
        "-fno-rtti", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-c", "tests/gic_contract.cpp",
        "-o", "out/gic_contract.o")
    options = ["-D", ROOT, "--local-module", f"soc:msm8953={SOC}"]
    run(*PY, BASE / "unixnu", "defconfig", "m1721_defconfig", *options)
    status = json.loads(run(*PY, BASE / "unixnu", "status", "--json", *options, capture=True))
    require(status["configured"] and status["name"] == "m1721" and
            status["board"]["arch"] == {"name": "arm64", "page_size": 4096} and
            status["board"]["ipsw"] == OS["ipsw"], "profile did not resolve")
    for name in ("ArmCpu", "DarwinBoot"):
        module = next(m for m in status["modules"] if m["name"] == name)
        require(Path(module["path"]).resolve() == ROOT / "drivers" / name, f"wrong {name} source")
    require(not status["patch_order"], "unexpected external XNU source modifications")
    flags = []
    if opt.dtc:
        flags += ["--dtc", opt.dtc.resolve()]
    if opt.ipsw:
        flags += ["--ipsw", opt.ipsw.resolve(), "--compare-apple"]
    if opt.device_files:
        boot = ROOT / ".local/capture/boot.img"
        flags += ["--boot", boot, "--live", ROOT / ".local/capture/live.dtb"]
        for variant in ([], ["--display"], ["--stripe"]):
            run(*PY, "scripts/handoff.py", boot, *variant)
    run(*PY, "scripts/check_board.py", *flags)
    run(*PY, BASE / "scripts/porting-record.py", "check", "--device", ROOT)


if __name__ == "__main__":
    main()
