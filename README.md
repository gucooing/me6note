# 魅蓝 Note 6 上的 XNU

**实机 XNU 已只读访问 iOS 系统磁盘，根卷尚未挂载。** SDCC1 读回了 OS 的 GPT、APFS 容器、System 卷 UUID，以及 SystemOS 的容器和两个文件的尾块。两个 BSD 设备已上线。内核在等待对应 UUID 的 `IOMedia` 时超时，尚未执行 `launchd`。

适用于 3 GiB / 32 GB 的魅蓝 Note 6（m1721，骁龙 625，TCL HX8399C）。[目标系统](os-profiles/ios-16.7.16-20H392/profile.toml)为 iPhone 8 的 iOS 16.7.16（D20AP，20H392）。[内核源码](vendor/xnu-8796)为 XNU 8796.141.3，使用 ARM64、4 KiB 页和单启动核。

## 启动路径

`fastboot boot` → LK → [UEFI](firmware) → [DarwinBoot](drivers/DarwinBoot/DarwinBootPkg/Driver/M1721Boot.c) → XNU → IOKit → BSD

固件从 46 MiB 只读内存卷读取 `KERNEL` 和 `KERNEL.ADT`，在 256 MiB 连续内存中启动内核。启动参数为 `-v cpus=1`。Android 用于放置文件、核对物理位置和进入 Fastboot。原生 XNU 运行时没有 ADB。

[只读存储驱动](vendor/xnu-8796/bsd/dev/m1721_disk.c)通过 SDCC1 读取手机内置存储上的两个普通文件。它只在设备树包含两份本机映射时启用。[M1721Block](drivers/M1721Block/M1721Block.cpp) 将校验过的 OS 和 SystemOS 交给 IOStorageFamily。只有 APFS 发布实际系统卷，BSD 才能按 UUID 匹配根设备。详见[硬件与启动判据](docs/hardware.md)和[分项状态](porting.toml)。

## 准备工具和产物

需要 Git、Python 3.11 以上、`dtc`、Zig 0.15.1、`unicorn==2.1.4`、`lzfse==0.4.2.post1`，连接手机时还需要 ADB 和 Fastboot。在仓库根目录运行以下命令。首次加 `--fetch` 获取固定版本依赖。以下示例使用 POSIX shell。

```sh
python scripts/verify_port.py --fetch
python scripts/build_kernel.py --storage --check-only
```

| 文件 | 来源 |
| --- | --- |
| `storage-input.macho` | [XNU 构建](https://github.com/gucooing/me6note/actions/workflows/kernel.yml)的 `m1721-xnu-storage`，或在装有 Xcode 和 iPhoneOS SDK 的 Mac 上运行 `python scripts/build_kernel.py --storage` |
| `SILICIUM_UEFI.fd` 与 `SHA256SUMS` | 同一次 [UEFI 构建](https://github.com/gucooing/me6note/actions/workflows/firmware.yml)的 `m1721-uefi-test` |
| `.local/capture/boot.img`、`.local/capture/live.dtb` | 目标机完整的 32 MiB 启动分区副本和 Android 运行时设备树 |
| `.local/ipsw/iPhone_4.7_P3_16.7.16_20H392_Restore.ipsw` | [iPhone10,1 的原版恢复包](https://ipsw.me/download/iPhone10,1/20H392/) |

UniXNU 首轮生成头文件和编译记录，随后编译库并重新链接。若首轮在链接时报告库符号缺失，查看任务是否继续进入第二轮。最终编译应输出 `Validated native ARM64 kernel` 并成功上传产物。

## 准备系统磁盘

先用下列命令核对本机资料和原包。展开命令只需执行一次，需约 7.67 GiB 空间，已有目标目录时会停止。

```sh
ipsw=.local/ipsw/iPhone_4.7_P3_16.7.16_20H392_Restore.ipsw
python scripts/verify_port.py --device-files --ipsw "$ipsw"
python scripts/check_board.py --ipsw "$ipsw" --prepare-volumes
```

手机需已启动 Android，允许 ADB 和 `su`，且 `userdata` 布局与[实机配置](docs/hardware.md)相同。首次传输运行 `python scripts/map_storage.py --stage`。该命令新建 `/data/local/tmp/m1721-ios-20H392/`，写入两个只读文件和一个映射工具，核对 SHA-256，再逐字节比对文件与分区。它不会写裸设备或覆盖已有目录。磁盘数据、设备标识和物理映射都留在本地。

## 本地预链接和临时启动

把下载的内核输入、固件和校验文件放在 `.local/artifacts/m1721/`。每次启动前运行映射命令，重新读取文件区段并比对首尾。加入 `--full` 可全量复核。`verify_port.py` 和 `check_board.py` 会覆盖 `out/m1721-test.adt`，需在映射前执行。

`storage-input.macho` 不能单独启动。[预链接工具](scripts/storage_prelink.py)从本地原包读取 APFS 和依赖，核对可执行内容、原包 CoreCrypto 完整性、启动入口和块设备的 190 个虚函数槽。每份新内核输入只需预链接一次，输出文件已存在时会停止。复用同一份预链接内核时仍需重新生成映射并打包。

```sh
dir=.local/artifacts/m1721
ipsw=.local/ipsw/iPhone_4.7_P3_16.7.16_20H392_Restore.ipsw
python scripts/map_storage.py
python scripts/storage_prelink.py --ipsw "$ipsw" --kernel "$dir/storage-input.macho" \
  --output "$dir/kernel.macho"
python scripts/pack_firmware.py --fd "$dir/SILICIUM_UEFI.fd" \
  --sha256 "$(awk 'NR==1 {print $1}' "$dir/SHA256SUMS")" \
  --boot .local/capture/boot.img --kernel "$dir/kernel.macho"
adb reboot bootloader
fastboot boot out/m1721-xnu-ram.img
```

镜像绑定本机当前文件位置，只用于临时启动。原包、预链接内核、启动镜像和设备标识均留在本地。若屏幕停止更新，保留末屏和本次未剥离的内核，长按电源键可重启回 Android。

如需单独排查 SDCC1，手动触发 XNU 构建并选中 `standalone`。该模式使用源码 CoreCrypto，只提供两个 BSD 设备。使用单独目录中的 `m1721-xnu-native/kernel.macho` 直接打包，跳过预链接步骤。
