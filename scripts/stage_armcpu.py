"""Stage a CPU0/timer-only GICv2 candidate without editing either upstream tree."""
import argparse
from pathlib import Path
import subprocess
from check_board import ROOT, require

DAISY = "71247e820ff148e39d0eda59af52bdfcfafc6163"
ARMCPU = "3c8744fc103254033712706f8c45d31d4e386a72"


def blob(repo, revision, name):
    return subprocess.check_output(["git", "-C", repo, "show", revision + ":" + name])


def adapt(text):
    def change(old, new):
        nonlocal text
        require(text.count(old) == 1, f"source drift near {old[:50]}")
        text = text.replace(old, new)

    def section(start, end, replacement):
        a = text.index(start)
        b = text.index(end, a)
        change(text[a:b], replacement)

    change('#include "ArmCpuSleep.h"', '#include "ArmCpuSleep.h"\n#include "M1721Gic.h"')
    # Never reprogram the Xiaomi board's PLLs or regulators on this handset.
    section('extern "C" vm_offset_t ml_io_map(', 'bool ArmCpu::start (IOService', '')
    change('  if (!secondary) { daisy_cpu_clock_init (); }\n', '')
    section('    unsigned smp = 0;', '  }\n  return IOCPU::probe',
            '    return nullptr; // m1721 first light: boot CPU only.\n')
    # Match exactly the first compatibility string in our ADT. Check the lengths
    # before reading the terminated string or the four little-endian reg values.
    section('  bool isV3 = (compatible', '  bool valid = (ranges',
            '  const bool isV3 = false;\n'
            '  const bool isV2 = compatible && compatible->getLength () >= sizeof ("arm,gic-400") &&\n'
            '      !memcmp (compatible->getBytesNoCopy (), "arm,gic-400", sizeof ("arm,gic-400"));\n')
    change('  OSData *strideProperty =', '''  if (valid) {
    valid = M1721Gic::matches (bus[0], bus[1], bus[2], regions[0], regions[1], regions[2], regions[3]);
  }
  OSData *strideProperty =''')
    change('kSgiPpiEnable | (1U << 20)', 'M1721Gic::Enable')
    change('static_cast<uint32_t> (id & 0x3ff)', 'M1721Gic::interruptId (static_cast<uint32_t> (id))')
    change('irqNum == 27 || (gIsGicV2 && irqNum == 20)',
           'gIsGicV2 ? irqNum == M1721Gic::Timer : irqNum == 27')
    # The older driver's optional SPI and suspend paths still assume GICv3.
    change('gSpiIpi = spiIpi == 1;', 'if (spiIpi != 0) { return false; }')
    change('if (sleep == 1 &&', 'if (!gIsGicV2 && sleep == 1 &&')
    change('  if (gDist == 0 || armcpu_gic_ready == 0 || handler == nullptr)',
           '  if (gIsGicV2) { return kIOReturnUnsupported; }\n'
           '  if (gDist == 0 || armcpu_gic_ready == 0 || handler == nullptr)')
    change('  if (gDist == 0 || gFrames == 0)', '  if (gIsGicV2 || gDist == 0 || gFrames == 0)')
    for fn in ('armcpu_ipi_selftest (uint64_t aff)', 'armcpu_sgi_selfprobe (uint64_t *out)'):
        marker = fn + '\n{\n'
        change(marker, marker + '  if (!armcpu_gic_ready || gIsGicV2) { return; }\n')
    change('  enableCPUTimeBase (false);\n  uint64_t value = 0;',
           '  enableCPUTimeBase (false);\n'
           '  if (gIsGicV2) { write32 (gFrames, 0, 0); return; }\n  uint64_t value = 0;')
    require("daisy_clk" not in text and "ml_io_map" not in text and "daisymhz" not in text,
            "unreviewed clock path")
    return text


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--daisy", type=Path, default=ROOT / ".local/ref/unixnu-daisy-ios16")
    parser.add_argument("--armcpu", type=Path, default=ROOT / ".local/ref/UniXNU/drivers/ArmCpu")
    args = parser.parse_args()
    driver = adapt(blob(args.daisy, DAISY, "drivers/ArmCpu.cpp").decode())
    files = {name: blob(args.armcpu, ARMCPU, name) for name in ("Info.plist", "ArmCpuSleep.h", "LICENSE")}
    files["ArmCpu.cpp"] = driver.encode()
    files["M1721Gic.h"] = (ROOT / "cpu/M1721Gic.h").read_bytes()
    out = ROOT / "out/drivers/ArmCpu"
    out.mkdir(exist_ok=True, parents=True)
    for name, data in files.items():
        (out / name).write_bytes(data)
    print(f"Staged {out}. XNU compilation and first interrupt pending.")
