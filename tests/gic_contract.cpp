#include "../drivers/ArmCpu/M1721Gic.h"
using namespace M1721Gic;

static_assert(matches(0, 0x1000000, 0xb000000, 0xa000000, 4096, 0xa002000, 4096));
static_assert(!matches(0, 0x1000000, 0xa002fff, 0xa000000, 4096, 0xa002000, 4096));
static_assert(!matches(0, 0x1000000, 0xb000000, 0xa000000, 4096, 0xa004000, 4096));
static_assert(!matches(0, 0, 0xffffffff, 0xb000000, 65536, 0xb002000, 131072));
static_assert(interruptId(0x1c00) == 0); // SGI from CPU 7
static_assert(interruptId(1023) == 1023);
static_assert(interruptId(20) == Timer);
static_assert(Enable == 0x100001);
