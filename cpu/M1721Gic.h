// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once
#include <stdint.h>

namespace M1721Gic {
// m1721's virtual timer is PPI 4. GIC PPIs start at INTID 16.
constexpr uint32_t Timer = 16 + 4;
constexpr uint32_t Enable = (1U << Timer) | 1U; // timer and SGI 0

// Reading IAR includes the source CPU in bits 12:10 for an SGI.
// Decode the INTID for dispatch and retain the original IAR for EOIR.
constexpr uint32_t interruptId(uint32_t iar) { return iar & 0x3ffU; }

// The ADT encodes offsets within arm-io. Check both windows before mapping.
constexpr bool matches(uint64_t origin, uint64_t phys, uint64_t span,
                       uint64_t dist, uint64_t distSize, uint64_t cpu, uint64_t cpuSize) {
    return origin == 0 && phys <= 0x0b000000 && span >= 0x0b003000 - phys &&
           dist == 0x0b000000 - phys && distSize == 0x1000 &&
           cpu == 0x0b002000 - phys && cpuSize == 0x1000;
}
} // namespace M1721Gic
