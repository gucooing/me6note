# 魅蓝 Note 6 上的 UniXNU

目标是在 3 GiB / 32 GB 版魅蓝 Note 6（`m1721`，骁龙 625）上原生运行 iPhone 8 的 iOS 16.7.16（`iPhone10,1`，D20AP，20H392）。

**实机已通过 UEFI 和 DarwinBoot 执行 ARM64 Mach-O 交接程序，并返回 Android。尚未在这台手机上确认 XNU 执行，也没有启动 iOS。** 本仓库不提供可刷入的系统镜像。

| 环节 | 当前能确认的结果 |
| --- | --- |
| 引导 | LK 临时加载镜像，UEFI 从只读 FAT16 卷读取 `KERNEL` 和 `KERNEL.ADT`。交接程序核对 Darwin 22 启动参数后，Linux 在 `0x40880000` 接管 |
| 内核 | [XNU 8796.141.3 源码](vendor/xnu-8796)、[CPU0 和 GICv2 驱动](drivers/ArmCpu)与[内核构建](.github/workflows/kernel.yml)均在仓库中。编译结果见 [Actions](https://github.com/gucooing/me6note/actions/workflows/kernel.yml) |
| 系统 | 原生内核构建不包含原机内核扩展和 iOS 根卷。尚未验证根卷挂载、`launchd`、SpringBoard 或触控 |
| 显示 | [内核文字控制台](vendor/xnu-8796/osfmk/console/video_console.c)将 32 位像素转成 LK 使用的 24 位格式。像素转换已在主机验证，实屏输出待验证 |

[硬件与实机判据](docs/hardware.md) · [分项状态](porting.toml) · [板级检查](https://github.com/gucooing/me6note/actions/workflows/board.yml) · [固件构建](https://github.com/gucooing/me6note/actions/workflows/firmware.yml)

## 在电脑上检查

需要 Git、Python 3.11 或更高版本、`dtc`、Zig 0.15.1 和 Python 包 `unicorn==2.1.4`。在仓库根目录运行。首次使用 `--fetch` 拉取固定版本的公开依赖，后续可省略。以下命令不连接手机。

```sh
python scripts/verify_port.py --fetch
python scripts/stage_firmware.py --check-only
python scripts/build_kernel.py --check-only
python scripts/pack_firmware.py
```

这些检查会生成 `out/m1721.dtb` 和 `out/m1721-test.adt`，核对内存边界、驱动选择、XNU 源码和归档步骤，并模拟入口汇编。测试 ADT 使用测试标识。打包脚本不带参数时不生成启动镜像。用 `zig cc -O2 tests/scanout.c -o out/scanout` 编译并运行生成的程序，可单独检查像素转换。

## 构建固件和内核

- **UEFI**　[Ubuntu 工作流](.github/workflows/firmware.yml)列出工具安装和完整构建命令。`python scripts/stage_firmware.py --fetch` 将 [m1721 平台](firmware)放进固定版本的 UEFI 工作区。固件使用仓库内的 [DarwinBoot](drivers/DarwinBoot)，输出 `SILICIUM_UEFI.fd` 和 `SHA256SUMS`。
- **XNU**　在具备 Xcode 和 iPhoneOS SDK 的 macOS 环境完成主机检查后运行 `python scripts/build_kernel.py`。[构建脚本](scripts/build_kernel.py)使用已提交的 XNU 子树，工作区有未提交的内核修改时会停止。成功时输出 `.local/ref/UniXNU/out/m1721/ios-16.7.16-20H392/m1721/kernel/kernel.macho`。`--check-only` 只检查输入，不编译。

## 使用本机文件

`.local/capture/boot.img` 必须是这台手机的完整 32 MiB 启动分区副本，`.local/capture/live.dtb` 是运行时 FDT。可另配 [iPhone 8 原包](https://ipsw.me/download/iPhone10,1/20H392/) 和 `lzfse==0.4.2.post1`，校验固件摘要、清单和设备树。原包仅用于本地比对。

```sh
python scripts/verify_port.py --device-files --ipsw .local/ipsw/iPhone_4.7_P3_16.7.16_20H392_Restore.ipsw
```

从同一份 UEFI 构建产物中取出固件和校验文件。下面的命令使用 POSIX shell，`firmware_dir` 指向解压后的目录。

```sh
firmware_dir=.local/artifacts/m1721
fd="$firmware_dir/SILICIUM_UEFI.fd"
sha=$(awk 'NR==1 {print $1}' "$firmware_dir/SHA256SUMS")
python scripts/pack_firmware.py --check-fd "$fd"
python scripts/pack_firmware.py --fd "$fd" --sha256 "$sha" --boot .local/capture/boot.img
```

| 输出 | 需要的输入 | 运行行为 |
| --- | --- | --- |
| `out/m1721-darwin-ram.img` | 上述命令 | 4 MiB 卷内是交接程序。成功后返回 Android，可读取 `ro.boot.m6uefi` |
| `out/m1721-xnu-ram.img` | 在最后一条命令追加 `--kernel <kernel.macho 的路径>` | 46 MiB 卷取代交接程序和 Linux。只尝试进入原生 XNU，不会自动回到 Android，尚未实机验证 |

这些镜像仅用于临时内存启动。不要写入 `boot`、`recovery` 或 `userdata`。手机备份、启动镜像、原始设备树、IPSW 和设备标识均留在仓库外或忽略目录中。
