# 魅蓝 Note 6 上的 UniXNU

目标是让 3 GiB / 32 GB 版魅蓝 Note 6（`m1721`，骁龙 625）原生启动 iPhone 8 的 iOS 16.7.16（`iPhone10,1`，D20AP，20H392）。目前已在实机验证 Android 引导器能临时执行独立 ARM64 代码并返回 Linux。**还没有进入 iOS，仓库内没有可直接刷入的系统镜像。**

| 阶段 | 验证结果 |
| --- | --- |
| 备份与恢复准备 | 实机核对 55 个 GPT 分区。除 userdata 外的 54 个镜像与手机二次读取结果一致。未做恢复写入 |
| 启动与显示 | 4 次内存启动，测得 EL1、入口地址、FDT、显示缓冲区，48 行色带抽样读回成功。普通重启后原引导分区校验一致 |
| 设备树与原包 | 已编译设备树，回读 UniXNU 生成的 ADT，与实机 FDT、原 Android 内核附带 DTB 和 iPhone 8 固件清单交叉核对 |
| UEFI | 初始 m1721 平台配置、GICv2 和 24 位画面参数，尚未实机启动 UEFI |
| XNU | 仓库内固定保存已完成平台修改的 8796.141.3 源码。CPU0 驱动和内核仍在移植 |
| 系统与外设 | 尚未挂载 iOS 根卷。触控、图形加速、联网、通话、声音和电源管理均未验证 |

[硬件测量与测试结果](docs/hardware.md) · [逐项进度](porting.toml) · [构建记录](https://github.com/gucooing/me6note/actions)

## 在电脑上复现

使用 Python 3.11 以上版本、Git、设备树编译器 dtc 和 Zig 0.15.1。首次运行会将固定版本的公开依赖放入忽略目录 `.local/ref`。后续可省略 `--fetch`。这些检查不连接手机。

```sh
python scripts/verify_port.py --fetch
python scripts/stage_firmware.py --check-only
```

模拟 ARM64 测试代码需要在本地虚拟环境中安装 `unicorn==2.1.4`，然后运行 `python scripts/emulate_handoff.py`。三种测试均检查跳回 Linux 的地址和入口寄存器。编译器和模拟器的安装方式见 [Linux 工作流](.github/workflows/board.yml)。

已有本机原始文件时，可将运行时 FDT 和完整 32 MiB 启动分区副本分别放到 `.local/capture/live.dtb` 和 `.local/capture/boot.img`。将完整 [iPhone 8 IPSW](https://ipsw.me/download/iPhone10,1/20H392/) 放到 `.local/ipsw/`。本地交叉检查还需 `lzfse==0.4.2.post1`。

```sh
python scripts/verify_port.py --device-files --ipsw .local/ipsw/iPhone_4.7_P3_16.7.16_20H392_Restore.ipsw
```

`out/m1721.dtb` 供 UniXNU 转换使用，不能代替原厂加载器所需的完整 DTB。`out/m1721-test.adt` 使用测试用标识，含每次变化的随机值。三个 `out/m1721-*.img` 诊断镜像仍然运行 Android，只用于已核对过硬件的临时内存启动。勿将其永久写入手机。

## 固件与内核

- [UEFI 工作流](.github/workflows/firmware.yml) 在固定版本的 [uefi-whyred](https://github.com/N1709/uefi-whyred) 中生成独立的 `Platforms/Meizu/m1721Pkg`。沿用其通用打包结构和 SimpleFbDxe，去掉小米的动态内存扩展驱动。首轮只允许受限的 DXE 堆。固件所用高地址、MMU 和控制台仍需独立实机验证。
- [内核工作流](.github/workflows/kernel.yml) 使用公开的 [Apple XNU](https://github.com/apple-oss-distributions/xnu/tree/xnu-8796.141.3)、Xcode 与 [UniXNU](https://github.com/UniXNU/UniXNU) 做编译测试，不使用真机数据或完整 IPSW。构建成功也不等同于生成可启动内核。后续仍需处理 ABI、内存交接、设备驱动和根卷挂载。
- GICv2 参考 [daisy 移植](https://github.com/d0pply/unixnu-daisy-ios16) 和 [MSM8953 通用配置](https://github.com/bodammadob/UniXNU-msm8953-common)。脚本将改动应用到忽略目录，保留原驱动许可证。早期驱动只选择启动核和计时器，禁止沿用供体的电压、频率和存储写入逻辑。
- 参考 [vince](https://github.com/zjh3215588/unixnu-vince)、[魅蓝 Android 配置](https://github.com/meizucustoms/android_device_meizu_m1721) 和 [postmarketOS 适配](https://github.com/ReMeizu/meizu-m1721-pmaports)。本机的具体地址、分区长度与触控型号以实测为准。

后续实机顺序采用 [UniXNU 启动检查](https://unixnu.com/zh/porting/bring-up)。先确认固件界面和独立日志，再验证 DarwinBoot、XNU 计时器和只读存储。任何分区写入前均需核对目标与回退路径。备份、真机标识、原始设备树和系统镜像均不应提交。
