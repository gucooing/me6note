// SPDX-License-Identifier: BSD-2-Clause-Patent
#include <Uefi.h>
#include <Library/UefiBootServicesTableLib.h>
#include <Library/UefiRuntimeServicesTableLib.h>
#include <Library/DebugLib.h>

// This is a temporary RAM-only bring-up driver. It intentionally reboots after
// five seconds so a UEFI run without USB/serial still has a visible checkpoint.
// The address is in the Android pstore reservation and is never a flash offset.
EFI_STATUS
EFIAPI
M1721ProbeEntry (
  IN EFI_HANDLE        ImageHandle,
  IN EFI_SYSTEM_TABLE  *SystemTable
  )
{
  volatile UINT32 *Marker = (volatile UINT32 *)(UINTN)0x9FF00000;
  Marker[0] = 0x4D313732; // M172
  Marker[1] = 0x55454649; // UEFI
  Marker[2] = 0x444F5845; // DOXE
  Marker[3] = 0x00000001;
  DEBUG ((DEBUG_ERROR, "M1721 UEFI DXE reached, rebooting in five seconds\n"));
  if (gST != NULL && gST->ConOut != NULL) {
    gST->ConOut->OutputString (gST->ConOut, L"m1721 UEFI DXE reached\r\n");
  }
  if (gBS != NULL) {
    gBS->Stall (5000000);
  }
  if (gRT != NULL) {
    gRT->ResetSystem (EfiResetCold, EFI_SUCCESS, 0, NULL);
  }
  return EFI_SUCCESS;
}
