// SPDX-License-Identifier: BSD-2-Clause-Patent
#include <Library/ConfigurationMapLib.h>

// RAM-only first stage. Do not inherit the other platform's PMIC, download
// cookies, storage policy, reset registers or fuse addresses.
STATIC EFI_CONFIGURATION_ENTRY_DESCRIPTOR mBoard[] = {
  {"EnableShell", 1},
  {"NumCpus", 8},
  {"NumActiveCores", 1},
  {"DBIDumpDDRBase", 0x9C3D0000},
  {"MaxLogFileSize", 0x8000},
  {"EnableLogFsSyncInRetail", 0}
};

VOID
GetConfigurationMap (
  OUT EFI_CONFIGURATION_ENTRY_DESCRIPTOR **ConfigurationDescriptor,
  OUT UINT8 *ConfigurationDescriptorCount)
{
  *ConfigurationDescriptor = mBoard;
  *ConfigurationDescriptorCount = ARRAY_SIZE (mBoard);
}
