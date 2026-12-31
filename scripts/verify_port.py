"""Run the host-side checks from a local, revision-pinned checkout. No USB access."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import tomllib

from check_board import ROOT, OS, require
from stage_armcpu import ARMCPU, DAISY

REF = ROOT / ".local/ref"
BASE = REF / "UniXNU"
SOC = REF / "UniXNU-msm8953-common"
KERNEL = REF / "xnu-8796"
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


def check_patches(status):
    # A temporary index keeps the clean XNU repository and working files unchanged.
    expected = OS["os"]["xnu_revision"]
    with TemporaryDirectory(dir=ROOT / "out") as tmp:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(tmp) / "index"))
        cmd = ["git", "-C", KERNEL]
        run(*cmd, "read-tree", expected, env=env)
        patches = status["patch_order"]
        require(len(patches) == 9, "unexpected patch plan")
        for patch in patches:
            run(*cmd, "apply", "--cached", patch, env=env)
        changes = run(*cmd, "diff", "--cached", "--name-only", expected, env=env, capture=True)
        require("osfmk/arm64/start.s" in changes and "makedefs/MakeInc.kernel" in changes,
                "expected boot and link changes")
        print(f"OK  {len(patches)} patches applied in order, {len(changes.splitlines())} source files")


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
        (SOC, feeds["msm8953"]["git"], feeds["msm8953"]["commit"]),
        (KERNEL, feeds["xnu"]["git"], feeds["xnu"]["commit"]),
        (REF / "unixnu-daisy-ios16", "https://github.com/d0pply/unixnu-daisy-ios16.git", DAISY)
    ]
    if opt.fetch:
        REF.mkdir(exist_ok=True, parents=True)
        for source in sources:
            fetch(*source)
        run("git", "-C", BASE, "submodule", "update", "--init", "--depth", "1", "--",
            "drivers/ArmCpu", "drivers/ArmDTPlatform", "drivers/DarwinBoot",
            "drivers/SoftwareAES", "drivers/GopFramebuffer", "kits/XnuPrelink")
    for repo, _, commit in [*sources, (BASE / "drivers/ArmCpu", None, ARMCPU)]:
        require((repo / ".git").exists(), f"missing {repo}, use --fetch")
        rev = run("git", "-C", repo, "rev-parse", "HEAD", capture=True).strip()
        require(rev == commit, f"different revision in {repo}")
    run(*PY, "-m", "unittest", "discover", "-s", "tests")
    run(*PY, "scripts/stage_armcpu.py")
    run("zig", "c++", "-target", "aarch64-freestanding-none", "-ffreestanding", "-fno-exceptions",
        "-fno-rtti", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-c", "tests/gic_contract.cpp",
        "-o", "out/gic_contract.o")
    options = ["-D", ROOT, "--local-module", f"soc:msm8953={SOC}",
               "--local-module", f"driver:ArmCpu={ROOT / 'out/drivers/ArmCpu'}"]
    run(*PY, BASE / "unixnu", "defconfig", "m1721_defconfig", *options)
    status = json.loads(run(*PY, BASE / "unixnu", "status", "--json", *options, capture=True))
    require(status["configured"] and status["name"] == "m1721" and
            status["board"]["arch"] == {"name": "arm64", "page_size": 4096} and
            status["board"]["ipsw"] == OS["ipsw"], "profile did not resolve")
    cpu = next(m for m in status["modules"] if m["name"] == "ArmCpu")
    require(Path(cpu["path"]).resolve() == ROOT / "out/drivers/ArmCpu", "wrong CPU candidate")
    check_patches(status)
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
