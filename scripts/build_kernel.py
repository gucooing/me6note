"""Build standalone m1721 XNU or the input for local D20AP storage prelink."""
import argparse
import os
import sys

from check_board import ROOT, OS, require
from verify_port import BASE, SOC, KERNEL, check_vendored_kernel, run


def kernel_reference():
    # UniXNU clones a Git commit whose root must be xnu/. Expose the exact
    # committed subtree in the build cache, without creating a repo in vendor/.
    check_vendored_kernel()
    relative = KERNEL.relative_to(ROOT).as_posix()
    require(not run("git", "status", "--porcelain", "--", relative, capture=True).strip(),
            "commit changes in vendor/xnu-8796 before building the kernel")
    tree = run("git", "rev-parse", "HEAD:" + relative, capture=True).strip()
    cache = ROOT / "out/xnu-input"
    if not (cache / ".git").exists():
        run("git", "clone", "--quiet", "--shared", "--no-checkout", ROOT, cache)
    require(run("git", "-C", cache, "rev-parse", "--show-toplevel", capture=True).strip().replace("\\", "/")
            == cache.as_posix(), "unexpected kernel cache")
    # Identical trees have the same build identity even across CI runners.
    env = os.environ.copy()
    for role in ("AUTHOR", "COMMITTER"):
        env.update({f"GIT_{role}_NAME": "m1721 build", f"GIT_{role}_EMAIL": "build@localhost",
                    f"GIT_{role}_DATE": "2000-01-01T00:00:00+0000"})
    revision = run("git", "-C", cache, "commit-tree", tree, "-m", "m1721 XNU input",
                   env=env, capture=True).strip()
    run("git", "-C", cache, "checkout", "-q", "--detach", revision)
    require(run("git", "-C", cache, "rev-parse", "HEAD^{tree}", capture=True).strip() == tree,
            "XNU build tree mismatch")
    print(f"XNU upstream {OS['os']['xnu_revision']}, device tree {tree}, build {revision}")
    return cache, revision


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-only", action="store_true")
    parser.add_argument("--storage", action="store_true", help="require local 20H392 prelink before boot")
    args = parser.parse_args()
    sys.path.insert(0, str(BASE / "scripts"))
    from unixnu import cli, feeds, kernel

    cache, revision = kernel_reference()
    jobs = min(os.cpu_count() or 1, 4)
    options = cli.parser().parse_args([
        "build", "kernel", "-D", str(ROOT), "--skip-prelink", "-j", str(jobs),
        "--local-module", f"soc:msm8953={SOC}", "--local-module", f"refer:xnu={cache}",
    ])
    ctx = cli.Context(options)
    if args.storage:
        # Keep the generated standalone .config intact, including for incremental builds.
        source = ctx.config_path.read_text()
        require(source.count('CONFIG_XNU_CRYPTO_BOOTSTRAP="source"') == 1,
                "regenerate m1721_defconfig before selecting storage")
        ctx.config_path = ctx.work / ".config.storage"
        ctx.config_path.write_text(source.replace('CONFIG_XNU_CRYPTO_BOOTSTRAP="source"',
                                                  'CONFIG_XNU_CRYPTO_BOOTSTRAP="prelinked"') +
                                   '\nCONFIG_XNU_EXTRA_LD_ARCHIVES="{tree}/build/m1721-block/M1721Block.o '
                                   '{tree}/build/m1721-block/bindings.o"\n')
        ctx.board["kernel"]["archives"].append("device:scripts/build_storage.py")
    # Keep the Apple revision in the OS profile. The build shell verifies the
    # commit of the local source it actually compiles, including device edits.
    ctx.board["os"]["xnu_revision"] = revision
    modules = feeds.resolve(ctx)
    require(modules["refer", "xnu"].path == cache, "UniXNU selected a different kernel")
    env = kernel.version_env(modules, ctx)
    require(env["UNIXNU_XNU_COMMIT"] == revision and env["UNIXNU_XNU_VERSION"] == OS["os"]["xnu_version"],
            "kernel reference and toolchain inputs disagree")
    pthread_tag = env["UNIXNU_LIBPTHREAD_TAG"]
    registration = (KERNEL / "bsd/kern/source_pthread_bootstrap.c").read_text(encoding="utf8")
    require(f'.version = "{pthread_tag.removeprefix("libpthread-")}"' in registration,
            "libpthread source and registration versions differ")
    flags = kernel.xnu_env(ctx)
    require(flags.get("XNU_NATIVE_ARCH_TIMER") == "1", "m1721 needs the ARM timer")
    provider = "prelinked" if args.storage else "source"
    require(flags.get("XNU_SOURCE_CORECRYPTO14") == "1" and flags.get("XNU_CRYPTO_BOOTSTRAP") == provider,
            f"expected {provider} corecrypto startup, rerun verify_port.py")
    native = ctx.board["kernel"].get("prelink", {}).get("kernel")
    require(native and native.endswith("/mach.development.bcm2837.unstripped"),
            "missing Darwin 22 native kernel output path")
    plan = [item["id"] if kind == "component" else item for kind, item in kernel.archive_plan(ctx)]
    require(ctx.need_config().get("XNU_BUILD_ARCHIVES") and
            {"ArmDTPlatform", "ArmCpu", "build-corecrypto-14.py --namespace",
             "build-libpthread-kernel.py"}.issubset(plan), "incomplete kernel archive plan")
    print("Kernel archives:", ", ".join(plan))
    print("Native kernel:", native)
    if not args.check_only:
        # newvers.pl otherwise records only the generic ios-obj directory.
        os.environ["KERNEL_BUILD_OBJROOT"] = f"m1721/xnu-{OS['os']['xnu_version']}/{revision[:12]}"
        # XNU make does not track changes to extra objects or absolute bindings.
        (ctx.tree / native).unlink(missing_ok=True)
        cli.cmd_build(ctx)
        objects = (ctx.tree / native).with_name("link.filelist").read_text().splitlines()
        missing = {"start.o", "locore.o", "cswitch.o", "pmap.o", "arm_vm_init.o", "video_console.o",
                   "m1721_sdcc.o", "m1721_disk.o"} - {
            name.rsplit("/", 1)[-1] for name in objects
        }
        require(not missing, f"missing ARM64 kernel link inputs: {sorted(missing)}")
        from pack_firmware import validate_kernel
        output = ctx.work / "kernel/kernel.macho"
        entry = validate_kernel(output.read_bytes(), storage_input=args.storage)
        if args.storage:
            require(b"__ZTV10M1721Block\0" in output.read_bytes(), "missing transport")
            output = output.replace(output.with_name("storage-input.macho"))
        print(f"Validated native ARM64 kernel: {output.stat().st_size} bytes, entry {entry:#x}, {provider} provider")


if __name__ == "__main__":
    main()
