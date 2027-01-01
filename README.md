# 魅蓝 Note 6 上的 iOS 16.7.16 启动移植

**实机已挂载 iOS 根卷，根卷认证返回 `EAUTH`（80）。** XNU 已在手机上运行，能从内置存储只读挂载 APFS 并取得根目录。内核停在 [`FSIOC_KERNEL_ROOTAUTH`](vendor/xnu-8796/bsd/kern/bsd_init.c#L923)，尚未执行 `/sbin/launchd`，也未进入 iOS 界面。

适用于 3 GiB / 32 GB 的魅蓝 Note 6（m1721，骁龙 625，TCL HX8399C）。[目标系统](os-profiles/ios-16.7.16-20H392/profile.toml)为 iPhone 8 的 iOS 16.7.16（D20AP，20H392）。[内核源码](vendor/xnu-8796)为 XNU 8796.141.3，使用 ARM64 和单启动核。实机已验证 1280 MiB 内存、16 KiB 虚拟内存页与 4 KiB 硬件页同时工作。

## 启动路径

`fastboot boot` → LK → [UEFI](firmware) → [DarwinBoot](drivers/DarwinBoot/DarwinBootPkg/Driver/M1721Boot.c) → XNU → IOKit → BSD

固件从 46 MiB 只读内存卷读取 `KERNEL` 和 `KERNEL.ADT`。DarwinBoot 从 1408 MiB 的高地址内存池中申请连续的 1280 MiB，实屏已确认 XNU 管理的容量。启动参数为 `-v cpus=1`。Android 用于放置文件、核对物理位置和进入 Fastboot。原生 XNU 运行时没有 ADB。

[只读存储驱动](vendor/xnu-8796/bsd/dev/m1721_disk.c)通过 SDCC1 读取两个普通文件。[M1721Block](drivers/M1721Block/M1721Block.cpp) 将校验过的 OS 和 SystemOS 交给 IOStorageFamily。原包 CoreCrypto、AppleImage4、AppleFSCompressionTypeZlib 和 APFS 已在手机上加载。详见[硬件与启动判据](docs/hardware.md)和[分项状态](porting.toml)。

## 根卷认证

| 恢复包内容 | 实机用途 | 镜像检查 |
| --- | --- | --- |
| OS | 按 UUID `CA538815-24C1-4EB7-9295-4D7B0F5BB9EE` 挂载为根卷 | 两个检查点均无快照和封印，当前事务号 257 |
| Cryptex1,SystemOS | 已发布为独立卷，包含 dyld 共享缓存 | 事务号 24，已封印，文件系统树根摘要与原包一致 |

[同版本的其他移植](docs/hardware.md#其他机型的根卷)采用了不同的根卷布局和验证方式。实屏显示本机 APFS 找不到默认根快照，随后报告 `booting xid: 0` 和 `root hash authentication is required`。抹除安装与升级安装使用同一份 OS。两者都提供目标根哈希和安装元数据，均未提供已封印的根快照。SystemOS 的封印只覆盖它自己的内容。

[Apple 安装授权](https://support.apple.com/guide/security/secure-software-updates-secf683e0b36/web)还会核对设备 ECID 和启动组件。目前没有找到适用于 m1721 的授权途径。实屏的 `EAUTH` 只表明挂载后的根卷认证失败，不能由此推断设备授权服务器的响应。

如果已有原包和展开的镜像，用 `python scripts/apfs_seal.py --require-sealed-root` 就能复核当前阻塞点，无需连接手机。退出码 3 表示缺少封印或快照。下文的临时启动步骤可复现实机挂载和认证结果。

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
python scripts/apfs_seal.py --ipsw "$ipsw"
python scripts/check_dyld.py --ipsw "$ipsw" --fetch
```

[卷检查](scripts/apfs_seal.py)从 OS 解压 `/sbin/launchd` 和 `/usr/lib/dyld`。两个文件的 91 条安装摘要、347 个代码页和原包信任缓存中的 CDHash 均匹配。默认退出码只表示检查是否执行成功。实机认证以 XNU 的结果为准。

[共享缓存检查](scripts/check_dyld.py)首次用 `--fetch` 获取固定版本的 [libzbitmap](https://github.com/eafer/libzbitmap)，以后可离线运行。SystemOS 的 44 份 ARM64 缓存文件包含 2,705 个镜像，203,204 个 APFS 数据页和 202,780 个签名覆盖的代码页全部匹配。这些结果来自主机，手机尚未执行这些文件。

手机需已启动 Android，允许 ADB 和 `su`，且 `userdata` 布局与[实机配置](docs/hardware.md)相同。首次传输运行 `python scripts/map_storage.py --stage`。该命令新建 `/data/local/tmp/m1721-ios-20H392/`，写入两个只读文件和一个映射工具，核对 SHA-256，再逐字节比对文件与分区。它不会写裸设备或覆盖已有目录。磁盘数据、设备标识和物理映射都留在本地。

## 本地预链接和临时启动

把下载的内核输入、固件和校验文件放在 `.local/artifacts/m1721/`。每次启动前运行映射命令，重新读取文件区段并比对首尾。加入 `--full` 可全量复核。`verify_port.py` 和 `check_board.py` 会覆盖 `out/m1721-test.adt`，需在映射前执行。

`storage-input.macho` 不能单独启动。[预链接工具](scripts/storage_prelink.py)从原包读取 APFS、AppleFSCompressionTypeZlib 及其依赖，核对 9 个扩展、原包 CoreCrypto 完整性、启动入口和块设备的 190 个虚函数槽。每份新内核输入只需预链接一次，输出文件已存在时会停止。启动副本省略 XNU 的本地调试记录，保留符号和地址。请保留同次构建的原始输入。复用内核时仍需重新映射并打包。

```sh
dir=.local/artifacts/m1721
ipsw=.local/ipsw/iPhone_4.7_P3_16.7.16_20H392_Restore.ipsw
python scripts/map_storage.py --ipsw "$ipsw"
python scripts/storage_prelink.py --ipsw "$ipsw" --kernel "$dir/storage-input.macho" \
  --output "$dir/kernel.macho"
python scripts/pack_firmware.py --fd "$dir/SILICIUM_UEFI.fd" \
  --sha256 "$(awk 'NR==1 {print $1}' "$dir/SHA256SUMS")" \
  --boot .local/capture/boot.img --kernel "$dir/kernel.macho"
adb reboot bootloader
fastboot boot out/m1721-xnu-ram.img
```

镜像绑定本机当前文件位置，只用于临时启动。打包器生成未签名的本地启动清单，记录固件、内核和恢复包组件摘要。清单不授予 Apple 信任。原包、预链接内核、启动镜像和设备标识均留在本地。

映射命令默认使用 XNU 的[四页分组](docs/hardware.md#虚拟内存页与代码签名)，也可显式指定 `--vm-16k`。实屏显示 `VM page 16 KiB, TG0=0 TG1=2`。可按需使用以下选项。

- `--vm-4k` 将虚拟内存页切回 4 KiB，仅用于内核诊断。该配置不支持原包共享缓存的 16 KiB 代码页。两种配置均保留根卷认证和原始代码签名检查。
- `--ramoops` 启用保留内存控制台。本机报告 `SYSTEM_RESET feature=-1`，内核会保留末屏。拍下日志后长按电源键可返回 Android。Android 就绪后，在下一次生成 ADT 前运行 `python scripts/read_console.py`。冷启动可能丢失日志，详见[日志与地址定位](docs/hardware.md#定位内核异常)。

如需单独排查 SDCC1，手动触发 XNU 构建并选中 `standalone`。该模式使用源码 CoreCrypto，只提供两个 BSD 设备。使用单独目录中的 `m1721-xnu-native/kernel.macho` 直接打包，跳过预链接步骤。
