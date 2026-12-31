# 魅蓝 Note 6 上的 XNU

**原生 XNU 已在魅蓝 Note 6 实机运行，屏幕能显示内核日志。** 实机已进入 IOKit 的平台初始化。镜像还没有 iOS 根卷，尚未启动 `launchd` 和 SpringBoard。

目标是骁龙 625 的 `m1721`（3 GiB 内存、32 GB 存储、TCL HX8399C 屏幕）。[系统配置](os-profiles/ios-16.7.16-20H392/profile.toml)以 iPhone 8 的 iOS 16.7.16（`iPhone10,1`，D20AP，20H392）为准，内核使用 [XNU 8796.141.3](vendor/xnu-8796)，ARM64、4 KiB 页、单启动核。

## 启动链

`fastboot boot` → LK → [UEFI](firmware) → [DarwinBoot](drivers/DarwinBoot/DarwinBootPkg/Driver/M1721Boot.c) → XNU → IOKit

- 固件从 46 MiB 只读内存卷加载 `KERNEL` 和 `KERNEL.ADT`。内核使用 256 MiB 连续内存，启动参数为 `-v cpus=1`。
- [设备树生成器](scripts/check_board.py)为中断控制器提供 IOKit 识别的 `AAPL,phandle`，并检查每个中断引用。独立内核在 IOKit 生成平台 UUID 前[注册 CoreCrypto 和内核随机数生成器](vendor/xnu-8796/osfmk/prng/prng_random.c)。
- [ArmCpu](drivers/ArmCpu)负责 CPU0、GICv2 和虚拟计时器。计时器中断、存储、根卷和用户空间各自需要实机证据。判读方法见[硬件与启动信号](docs/hardware.md)，分项进度见 [porting.toml](porting.toml)。

## 准备内核与固件

使用 Git、Python 3.11 以上版本、`dtc`、Zig 0.15.1 和 `unicorn==2.1.4`。在仓库根目录运行以下命令。首次用 `--fetch` 获取固定版本的依赖，后续可省略。检查不会连接手机。

```sh
python scripts/verify_port.py --fetch
python scripts/build_kernel.py --check-only
```

第一步会生成 `out/m1721.dtb` 和 `out/m1721-test.adt`，后者使用测试标识和新生成的启动随机种子。第二步检查内核输入与编译配置。

| 产物 | 获取方式 |
| --- | --- |
| `kernel.macho` | 从 [XNU 构建](https://github.com/gucooing/me6note/actions/workflows/kernel.yml)下载 `m1721-xnu-native`。本地编译需要 Xcode 和 iPhoneOS SDK，按[工作流](.github/workflows/kernel.yml)准备工具，提交内核源码修改后运行 `python scripts/build_kernel.py` |
| `SILICIUM_UEFI.fd` 与 `SHA256SUMS` | 从同一次 [UEFI 构建](https://github.com/gucooing/me6note/actions/workflows/firmware.yml)下载 `m1721-uefi-test`，或按 [Ubuntu 构建步骤](.github/workflows/firmware.yml)生成 |

首次编译时，UniXNU 先生成内核头文件和编译记录，再构建 CoreCrypto、ArmCpu 等库并重新链接。第一轮 `kernel-bootstrap.log` 可能报告尚未生成的库符号缺失。以最终的 `Validated native ARM64 kernel`、产物上传结果和任务状态为准。若构建在生成编译记录时终止，先查该步骤的首条编译错误。

## 打包原生内核

将三个产物放在 `.local/artifacts/m1721/`。本机的 `.local/capture/boot.img` 应为完整 32 MiB 启动分区副本，`.local/capture/live.dtb` 为 Android 运行时设备树。以下命令使用 POSIX shell。

```sh
python scripts/verify_port.py --device-files
dir=.local/artifacts/m1721
python scripts/pack_firmware.py --fd "$dir/SILICIUM_UEFI.fd" \
  --sha256 "$(awk 'NR==1 {print $1}' "$dir/SHA256SUMS")" \
  --boot .local/capture/boot.img --kernel "$dir/kernel.macho"
```

打包会复查固件摘要、内核入口、CoreCrypto 启动顺序、设备树和内存卷内容，输出 `out/m1721-xnu-ram.img`。**保留 `--kernel` 参数。** 省略它会生成独立的交接诊断镜像，运行后返回 Linux。

只在已备份、型号匹配且允许临时启动的设备上使用。手机进入 Fastboot 后运行以下命令。

```sh
fastboot boot out/m1721-xnu-ram.img
```

原生模式没有自动返回 Android 的路径。若发生 panic，拍下末屏的 `pc`、`lr`、`esr` 和 `far`，长按电源键重启。**不要将镜像写入任何分区。** 备份、设备标识和生成的镜像均留在本地。

[原版 IPSW](https://ipsw.me/download/iPhone10,1/20H392/) 可用于核对清单、产品字段和两个 APFS 容器的大小。安装 `lzfse==0.4.2.post1` 后，给 `verify_port.py` 加上 `--ipsw <本地文件>` 即可。此检查不会把 iOS 系统卷加入镜像。
