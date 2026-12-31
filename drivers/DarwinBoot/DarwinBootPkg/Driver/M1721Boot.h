// SPDX-License-Identifier: BSD-2-Clause-Patent
#ifndef M1721_BOOT_H
#define M1721_BOOT_H
#include <Protocol/Bds.h>

extern EFI_BDS_ARCH_PROTOCOL mM1721Bds;

#define M1721_DISK_BASE     0x40480000U
#define M1721_DISK_SIZE     0x00400000U
// A native payload occupies both reserved ranges below the Qualcomm FDT.
#define M1721_NATIVE_SIZE   0x02E00000U
#define M1721_LINUX         0x40880000U
#define M1721_FDT           0x43400000U
#define M1721_RETURN        0x40080400U
#define M1721_SHADOW        0x90600000U

STATIC_ASSERT (M1721_DISK_BASE + M1721_DISK_SIZE == M1721_LINUX, "diagnostic FAT size");
STATIC_ASSERT (M1721_DISK_BASE + M1721_NATIVE_SIZE <= M1721_FDT, "native FAT overlaps FDT");

VOID EFIAPI DarwinEnter (UINT64 Args, UINT64 Entry, UINT64 Memory, UINT64 Size, UINT64 VideoBase, UINT64 VideoBytes);
#endif
