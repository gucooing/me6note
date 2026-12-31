// SPDX-License-Identifier: BSD-2-Clause-Patent
// Expose only the RAM FAT16 volume selected by the boot shim. Never scan eMMC.
#include <Uefi.h>
#include <Guid/EventGroup.h>
#include <Library/BaseLib.h>
#include <Library/BaseMemoryLib.h>
#include <Library/DebugLib.h>
#include <Library/UefiBootServicesTableLib.h>
#include <Library/UefiLib.h>
#include <Protocol/BlockIo.h>
#include <Protocol/DevicePath.h>
#include <Protocol/SimpleFileSystem.h>
#include <Protocol/UniXNULoader.h>
#include "M1721Boot.h"

#define SECTOR 512

#pragma pack(1)
STATIC struct {
  VENDOR_DEVICE_PATH       Vendor;
  EFI_DEVICE_PATH_PROTOCOL End;
} mPath = {
  {
    { HARDWARE_DEVICE_PATH, HW_VENDOR_DP, { sizeof (VENDOR_DEVICE_PATH), 0 } },
    { 0x5847C1F4, 0x8EF6, 0x4193, { 0xAF, 0x7F, 0x8E, 0xCF, 0xC8, 0xC6, 0x53, 0x83 } }
  },
  { END_DEVICE_PATH_TYPE, END_ENTIRE_DEVICE_PATH_SUBTYPE, { sizeof (EFI_DEVICE_PATH_PROTOCOL), 0 } }
};
#pragma pack()

STATIC EFI_BLOCK_IO_MEDIA mMedia = {
  .MediaId = 1, .MediaPresent = TRUE, .LogicalPartition = TRUE, .ReadOnly = TRUE,
  .BlockSize = SECTOR, .IoAlign = 1, .LastBlock = M1721_DISK_SIZE / SECTOR - 1
};

STATIC EFI_STATUS EFIAPI
ResetDisk (EFI_BLOCK_IO_PROTOCOL *This, BOOLEAN Extended)
{
  return EFI_SUCCESS;
}

STATIC EFI_STATUS EFIAPI
ReadDisk (EFI_BLOCK_IO_PROTOCOL *This, UINT32 Id, EFI_LBA Lba, UINTN Bytes, VOID *Buffer)
{
  if (Id != mMedia.MediaId) { return EFI_MEDIA_CHANGED; }
  if (Bytes % SECTOR != 0) { return EFI_BAD_BUFFER_SIZE; }
  if ((Buffer == NULL) || (Lba > mMedia.LastBlock) ||
      (Bytes / SECTOR > mMedia.LastBlock + 1 - Lba)) { return EFI_INVALID_PARAMETER; }
  CopyMem (Buffer, (CONST UINT8 *)(UINTN)M1721_DISK_BASE + Lba * SECTOR, Bytes);
  return EFI_SUCCESS;
}

STATIC EFI_STATUS EFIAPI
WriteDisk (EFI_BLOCK_IO_PROTOCOL *This, UINT32 Id, EFI_LBA Lba, UINTN Bytes, VOID *Buffer)
{
  return EFI_WRITE_PROTECTED;
}

STATIC EFI_STATUS EFIAPI
FlushDisk (EFI_BLOCK_IO_PROTOCOL *This)
{
  return EFI_SUCCESS;
}

STATIC EFI_BLOCK_IO_PROTOCOL mDisk = {
  EFI_BLOCK_IO_PROTOCOL_REVISION, &mMedia, ResetDisk, ReadDisk, WriteDisk, FlushDisk
};

STATIC EFI_STATUS
StartPayload (UINT32 *Stage)
{
  EFI_STATUS                   Status;
  EFI_HANDLE                   Disk;
  EFI_SIMPLE_FILE_SYSTEM_PROTOCOL *Fs;
  UNIXNU_LOADER_PROTOCOL       *Loader;
  UNIXNU_LOADER_BOOT_REQUEST   Request;

  *Stage = 1;
  if ((CompareMem ((VOID *)(UINTN)(M1721_DISK_BASE + 3), "M1721FAT", 8) != 0) ||
      (gST->ConOut == NULL)) { return EFI_NOT_READY; }
  Disk = NULL;
  Status = gBS->InstallMultipleProtocolInterfaces (
                  &Disk, &gEfiDevicePathProtocolGuid, &mPath,
                  &gEfiBlockIoProtocolGuid, &mDisk, NULL);
  if (EFI_ERROR (Status)) { return Status; }
  *Stage = 2;
  // DiskIo and FAT both attach to this handle. Reconnect after DiskIo binds.
  gBS->ConnectController (Disk, NULL, NULL, TRUE);
  if (EFI_ERROR (gBS->HandleProtocol (Disk, &gEfiSimpleFileSystemProtocolGuid, (VOID **)&Fs))) {
    gBS->ConnectController (Disk, NULL, NULL, TRUE);
  }
  Status = gBS->HandleProtocol (Disk, &gEfiSimpleFileSystemProtocolGuid, (VOID **)&Fs);
  if (EFI_ERROR (Status)) { return Status; }
  *Stage = 3;
  Status = gBS->LocateProtocol (&gUniXNULoaderProtocolGuid, NULL, (VOID **)&Loader);
  if (EFI_ERROR (Status)) { return Status; }
  if (Loader->Revision != UNIXNU_LOADER_REVISION) { return EFI_INCOMPATIBLE_VERSION; }

  ZeroMem (&Request, sizeof (Request));
  Request.Volume = Disk;
  Request.KernelPath = L"\\KERNEL";
  Request.BootArgs = L"-v cpus=1";
  *Stage = 4;
  return Loader->Boot (Loader, &Request);
}

STATIC VOID EFIAPI
M1721Boot (EFI_BDS_ARCH_PROTOCOL *This)
{
  EFI_STATUS Status;
  UINT32 Stage;
  UINTN Size, Key, Stride, Attempt;
  UINT32 Version;
  BOOLEAN Native;
  CONST VOID *Marker;
  STATIC EFI_MEMORY_DESCRIPTOR Map[2048];

  // A bare FD or a different LK layout must never jump to a guessed address.
  Marker = (CONST VOID *)(UINTN)(M1721_RETURN - 8);
  Native = CompareMem (Marker, "M6NATIVE", 8) == 0;
  if ((!Native && ((CompareMem (Marker, "M6RETURN", 8) != 0) ||
                   (*(volatile UINT32 *)(UINTN)(M1721_LINUX + 56) != 0x644D5241U))) ||
      (*(volatile UINT32 *)(UINTN)M1721_FDT != 0xEDFE0DD0U)) {
    DEBUG ((DEBUG_ERROR, "m1721: incompatible Android handoff\n"));
    CpuDeadLoop ();
  }
  mMedia.LastBlock = (Native ? M1721_NATIVE_SIZE : M1721_DISK_SIZE) / SECTOR - 1;

  EfiEventGroupSignal (&gEfiEndOfDxeEventGroupGuid);
  EfiSignalEventReadyToBoot ();
  Status = StartPayload (&Stage);
  DEBUG ((DEBUG_ERROR, "m1721: stage %u returned %r\n", Stage, Status));
  // The diagnostic shim returns this to Android. The native shim displays
  // the failed stage and stops, since the larger volume replaces Linux.
  Stage = (Stage << 24) | ((UINT32)Status & 0xFFFFFF);
  for (Attempt = 0; Attempt < 3; Attempt++) {
    Size = sizeof (Map);
    Status = gBS->GetMemoryMap (&Size, Map, &Key, &Stride, &Version);
    if (EFI_ERROR (Status)) { break; }
    Status = gBS->ExitBootServices (gImageHandle, Key);
    if (!EFI_ERROR (Status)) {
      DarwinEnter (Stage, M1721_RETURN, M1721_FDT, SIZE_2MB, 0, 0);
      CpuDeadLoop ();
    }
    if (Status != EFI_INVALID_PARAMETER) { break; }
  }
  CpuDeadLoop ();
}

EFI_BDS_ARCH_PROTOCOL mM1721Bds = { M1721Boot };
