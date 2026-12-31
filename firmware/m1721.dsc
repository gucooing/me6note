# SPDX-License-Identifier: BSD-2-Clause-Patent
[Defines]
  PLATFORM_NAME = m1721
  PLATFORM_GUID = 86EB65D8-8F52-4D8F-9A15-AE5AAE62E0AB
  PLATFORM_VERSION = 0.1
  DSC_SPECIFICATION = 0x00010005
  OUTPUT_DIRECTORY = Build/m1721Pkg
  SUPPORTED_ARCHITECTURES = AARCH64
  BUILD_TARGETS = DEBUG|RELEASE
  SKUID_IDENTIFIER = DEFAULT
  FLASH_DEFINITION = m1721Pkg/m1721.fdf
  USE_CUSTOM_DISPLAY_DRIVER = 0
  USE_PHYSICAL_TIMER = 0
  HAS_ACTLR_EL1_UNIMPLEMENTED_ERRATA = 0
  HAS_AMCNTENSET0_EL0_UNIMPLEMENTED_ERRATA = 0
  HAS_GIC_V3_WITHOUT_IRM_FLAG_SUPPORT_ERRATA = 0
  HAS_PSCI_MEMPROTECT_FAILING_ERRATA = 1

!include QcomPkg/QcomPkg.dsc.inc

[BuildOptions]
  *_*_AARCH64_CC_FLAGS = -march=armv8-a -mcpu=cortex-a53

[PcdsFixedAtBuild]
  gArmTokenSpaceGuid.PcdSystemMemoryBase|0x80000000
  gArmPlatformTokenSpaceGuid.PcdCPUCoresStackBase|0x9C390000
  gArmPlatformTokenSpaceGuid.PcdCPUCorePrimaryStackSize|0x40000
  gArmPlatformTokenSpaceGuid.PcdCoreCount|8
  gArmPlatformTokenSpaceGuid.PcdClusterCount|2
  gArmTokenSpaceGuid.PcdGicDistributorBase|0x0B000000
  gArmTokenSpaceGuid.PcdGicInterruptInterfaceBase|0x0B002000
  gArmTokenSpaceGuid.PcdGicRedistributorsBase|0
  gArmTokenSpaceGuid.PcdArmArchTimerSecIntrNum|18
  gArmTokenSpaceGuid.PcdArmArchTimerIntrNum|19
  gArmTokenSpaceGuid.PcdArmArchTimerVirtIntrNum|20
  gArmTokenSpaceGuid.PcdArmArchTimerHypIntrNum|17
  gSiliciumPkgTokenSpaceGuid.PcdFrameBufferWidth|1080
  gSiliciumPkgTokenSpaceGuid.PcdFrameBufferHeight|1920
  gSiliciumPkgTokenSpaceGuid.PcdFrameBufferColorDepth|24
  gSiliciumPkgTokenSpaceGuid.PcdSmbiosSystemManufacturer|"Meizu"
  gSiliciumPkgTokenSpaceGuid.PcdSmbiosSystemModel|"M6 Note"
  gSiliciumPkgTokenSpaceGuid.PcdSmbiosSystemRetailModel|"m1721"
  gSiliciumPkgTokenSpaceGuid.PcdSmbiosSystemRetailSku|"m1721-3-32"
  gSiliciumPkgTokenSpaceGuid.PcdSmbiosSystemBoardModel|"M6 Note"
  gSiliciumPkgTokenSpaceGuid.PcdSmbiosProcessorModel|"Snapdragon 625"
  gSiliciumPkgTokenSpaceGuid.PcdSmbiosProcessorPartNumber|"MSM8953"
  gQcomPkgTokenSpaceGuid.PcdPlatformType|"LA"
  gQcomPkgTokenSpaceGuid.PcdBuildXblHobs|FALSE

[LibraryClasses]
  MemoryMapLib|m1721Pkg/Library/MemoryMapLib/MemoryMapLib.inf
  ConfigurationMapLib|m1721Pkg/Library/ConfigurationMapLib/ConfigurationMapLib.inf
  AcpiTableUpdateLib|BlackboltPkg/Library/AcpiTableUpdateLib/AcpiTableUpdateLib.inf
  IoLib|MdePkg/Library/BaseIoLibIntrinsic/BaseIoLibIntrinsic.inf
  UniXNULib|UniXNUPkg/Library/UniXNULib/UniXNULib.inf
  FdtLib|MdePkg/Library/BaseFdtLib/BaseFdtLib.inf

[Components]
  UniXNUPkg/Application/UniXNU/UniXNU.inf
  UniXNUPkg/Driver/UniXNUDxe/UniXNUDxe.inf
  UniXNUPkg/Driver/UniXNURamDiskDxe/UniXNURamDiskDxe.inf
  DarwinBootPkg/Driver/DarwinBoot.inf
  m1721Pkg/Drivers/M1721ProbeDxe/M1721ProbeDxe.inf
