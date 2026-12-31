// SPDX-License-Identifier: BSD-2-Clause-Patent
#ifndef M1721_BOOT_H
#define M1721_BOOT_H
#include <Protocol/Bds.h>

extern EFI_BDS_ARCH_PROTOCOL mM1721Bds;

#define M1721_DISK_BASE     0x40480000U
#define M1721_DISK_SIZE     0x00400000U
#define M1721_LINUX         0x40880000U
#define M1721_FDT           0x43400000U
#define M1721_RETURN        0x40080400U
#define M1721_SHADOW        0x90600000U

VOID EFIAPI DarwinEnter (UINT64 Args, UINT64 Entry, UINT64 Memory, UINT64 Size, UINT64 VideoBase, UINT64 VideoBytes);
#endif
