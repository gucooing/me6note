// SPDX-License-Identifier: BSD-2-Clause-Patent
#ifndef DARWIN_BOOT_VIDEO_H_
#define DARWIN_BOOT_VIDEO_H_

#include <Uefi.h>
#include <Library/BaseMemoryLib.h>
#include <Protocol/GraphicsOutput.h>
#include "M1721Boot.h"

STATIC
EFI_STATUS
DarwinBootVideoFromGop (CONST EFI_GRAPHICS_OUTPUT_PROTOCOL *Gop, UINT64 Video[6])
{
  EFI_GRAPHICS_OUTPUT_MODE_INFORMATION *Info;
  UINT64 RowBytes;
  UINT64 Bytes;

  ZeroMem (Video, 6 * sizeof (*Video));
  if ((Gop->Mode == NULL) || (Gop->Mode->Info == NULL) ||
      (Gop->Mode->SizeOfInfo < sizeof (*Info))) { return EFI_COMPROMISED_DATA; }
  Info = Gop->Mode->Info;
  // The scanout has three bytes per pixel. Give 32-bit Darwin clients a
  // separate surface inside the reserved splash tail, never the live pixels.
  if ((Info->PixelFormat == PixelBitMask) &&
      (Info->PixelInformation.RedMask == 0xFF0000) &&
      (Info->PixelInformation.GreenMask == 0xFF00) &&
      (Info->PixelInformation.BlueMask == 0xFF) &&
      (Info->PixelInformation.ReservedMask == 0) &&
      (Info->HorizontalResolution == 1080) && (Info->VerticalResolution == 1920) &&
      (Info->PixelsPerScanLine == 1080) && (Gop->Mode->FrameBufferBase == 0x90001000) &&
      (Gop->Mode->FrameBufferSize == 1080 * 1920 * 3)) {
    Video[0] = M1721_SHADOW;
    Video[1] = 1;
    Video[2] = 1080 * 4;
    Video[3] = 1080;
    Video[4] = 1920;
    Video[5] = 32;
    return EFI_SUCCESS;
  }
  if (Info->PixelFormat != PixelBlueGreenRedReserved8BitPerColor) { return EFI_UNSUPPORTED; }
  RowBytes = (UINT64)Info->PixelsPerScanLine * 4;
  if ((Info->HorizontalResolution == 0) || (Info->VerticalResolution == 0) ||
      (Info->PixelsPerScanLine < Info->HorizontalResolution) ||
      (Info->VerticalResolution > MAX_UINT64 / RowBytes)) { return EFI_COMPROMISED_DATA; }
  Bytes = RowBytes * Info->VerticalResolution;
  if ((Gop->Mode->FrameBufferBase == 0) || (Gop->Mode->FrameBufferBase & 3) ||
      (Gop->Mode->FrameBufferSize < Bytes) ||
      (Gop->Mode->FrameBufferBase > MAX_UINT64 - Gop->Mode->FrameBufferSize)) { return EFI_COMPROMISED_DATA; }
  Video[0] = Gop->Mode->FrameBufferBase;
  Video[1] = 1;
  Video[2] = RowBytes;
  Video[3] = Info->HorizontalResolution;
  Video[4] = Info->VerticalResolution;
  Video[5] = 32;
  return EFI_SUCCESS;
}

#endif
