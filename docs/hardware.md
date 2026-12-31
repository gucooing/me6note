# m1721 硬件与启动判据

适用范围为 3 GiB / 32 GB 版魅蓝 Note 6，TCL HX8399C 屏幕，FocalTech 触控。其他内存容量、换屏机和不同触控批次需要重新核对地址与驱动绑定。下文的地址区间均包含起点，不包含终点。

## 如何判断启动到了哪一步

### 交接镜像

`out/m1721-darwin-ram.img` 的执行顺序为 LK → [入口汇编](../firmware/entry.S) → UEFI → [DarwinBoot](../drivers/DarwinBoot/DarwinBootPkg/Driver/M1721Boot.c) → [Mach-O 交接程序](../probe/darwin.S) → Linux → Android。使用 `fastboot boot` 临时加载，Android 返回后读取结果。

```sh
adb shell getprop ro.boot.m6uefi
adb shell getprop sys.boot_completed
```

本机验证值为 `6d172101-a9004000-10000000-00003a74-90600000-0124f800`，Android 启动完成值为 `1`。各字段按十六进制读取。

| 字段 | 本机值 | 判据 |
| --- | --- | --- |
| 状态 | `6d172101` | 交接程序已执行并通过启动参数检查。`6d000001` 至 `6d000005` 依次表示执行环境、参数地址、ABI、设备树或视频参数异常 |
| 物理基址 | `a9004000` | DarwinBoot 在独立内存池中分配的地址，按本次结果读取 |
| 内存大小 | `10000000` | 交给载荷的连续窗口为 256 MiB |
| ADT 长度 | `00003a74` | 14,964 字节，随设备树内容变化 |
| 视频地址 | `90600000` | 32 位缓冲区 |
| 计时器 | `0124f800` | 19,200,000 Hz |

若状态最高字节为 `01`、`02`、`03` 或 `04`，分别检查内存盘、FAT 文件系统、加载协议或载荷加载。低 24 位是 EFI 返回值。USB 断开、出现开机画面或 ADB 没有返回都不足以确定执行位置。

### 原生内核镜像

`out/m1721-xnu-ram.img` 使用独立的 `M6NATIVE` 入口，没有 Linux 回跳路径。以下信号来自代码和主机验证，尚未在本机用真实内核确认。

| 可见信号 | 产生位置 | 能确认的范围 |
| --- | --- | --- |
| 左上角 1 至 4 条品红色横条 | [入口汇编](../firmware/entry.S) | 固件返回了错误，横条数对应上述 EFI 阶段。程序停止，需手动重启 |
| 右下角绿色方块 | [DarwinEnter](../drivers/DarwinBoot/DarwinBootPkg/Driver/Entry.S) | 固件即将关闭 MMU 并交接 |
| 绿色方块右侧的白色方块 | [XNU 启动核入口](../vendor/xnu-8796/osfmk/arm64/m1721_entry.s) | XNU 已进入 `start_first_cpu`，可读启动参数。尚不能证明中断、根卷或用户空间正常 |
| 内核文字 | [XNU 视频控制台](../vendor/xnu-8796/osfmk/console/video_console.c) | 内核已映射两块缓冲区并打开文字控制台。清屏会覆盖之前的方块 |

内核继续启动需要独立证据。检查 CPU0 的计时器中断是否持续增长、系统卷能否挂载、`launchd` 能否启动，最后用 SpringBoard 可见画面和触控响应验证交互。

## 内存边界

| 地址区间或起点 | 用途 |
| --- | --- |
| `0x40000000–0x100000000` | 两个物理内存区，分界在 `0x80000000`。七段固定保留区见 [m1721.dts](../dts/m1721.dts) |
| `0x40080000–0x40480000` | LK 在 EL1 进入的 ARM64 入口和待搬运的固件 |
| `0x40480000–0x40880000` | 诊断用 4 MiB FAT16。Linux 紧随其后，入口为 `0x40880000` |
| `0x40480000–0x43280000` | 原生内核模式的 46 MiB FAT16，和上一行互斥 |
| `0x43400000`、`0x43600000` | LK 传入的高通 FDT 和 Android 内存盘，各保留 2 MiB |
| `0x90001000–0x91400000` | 开机显示保留区 |
| `0x9c000000–0x9c300000` | 搬运后的 UEFI FD |
| `0x9ff00000–0xa0000000` | Android pstore，保留 |
| `0xa8000000–0xc0000000` | 384 MiB 独立内存池，供 DarwinBoot 申请 256 MiB 连续窗口 |

Android v0 镜像头使用基址 `0x80000000` 和 2048 字节分页，运行地址以 LK 实测为准。用于生成 ADT 的精简 DTB 不能替代手机原始 DTB。[内存映射](../firmware/MemoryMapLib.c)和[主机检查](../scripts/stage_firmware.py)共同约束分配范围。

## 处理器、显示与输入

- UniXNU 的构建目录使用 `BCM2837` 名称。m1721 选用公开 ARM64 入口、异常向量和页表实现，不使用树莓派的串口、GPIO、中断控制器或固定崩溃日志地址。硬件性能计数器不可用。
- 八个 Cortex-A53 核心的 MPIDR 低位为 0–3 和 `0x100–0x103`，PSCI 使用 SMC。内核使用 `cpus=1`。GICv2 的分发器和 CPU 接口分别在 `0x0b000000` 和 `0x0b002000`，各占 4 KiB。虚拟定时器为 PPI 4，对应 INTID 20。
- HX8399C 为 1080 × 1920、60 Hz。LK 的 RGB888 扫描区为 `0x90001000–0x905efc00`，每行 3240 字节。Darwin 的 32 位缓冲区在 `0x90600000–0x90de9000`，每行 4320 字节。Android 的 `fb0` 每行 4352 字节。
- [像素转换](../vendor/xnu-8796/osfmk/console/m1721_scanout.h)按 GOP 掩码保留每个像素的低三个字节。内核只在本机地址、分辨率、行距及映射长度匹配时同步文字、光标、滚屏和清屏。用户界面的图层合成仍需单独适配。
- 本机 `fts_ts` 绑定 QUP3（`0x078b7000`，400 kHz）上的 `0x38`。复位和中断分别用 GPIO 64 和 65，供电为 PM8953 L6 和 L10，Home 键为 GPIO 141。设备树中的其他候选节点未在本机绑定。

## 存储和恢复范围

SDCC1 控制器位于 `0x07824900`。eMMC 共 61,071,360 个 512 字节扇区。GPT 有 55 个分区，`boot` 为 p21、32 MiB，`recovery` 为 p22、64 MiB。Fastboot 的下载上限不能用作分区大小。固件只暴露只读内存卷，项目未配置 eMMC 写入。

除 `userdata` 外的 54 份分区副本均已核对摘要。临时启动后，`aboot`、`boot`、`recovery` 的 SHA-256 与备份一致。整盘在线分块副本不保证所有可写分区处于同一时刻，未包含 RPMB。未验证分区恢复写入。

## 参考资料

[同芯片 daisy 的 iOS 16 移植](https://github.com/d0pply/unixnu-daisy-ios16)和 [vince](https://github.com/zjh3215588/unixnu-vince)用于对照启动、显示和内核构建。[m1721 的 postmarketOS 配置](https://github.com/ReMeizu/meizu-m1721-pmaports)与 [Android 板级配置](https://github.com/meizucustoms/android_device_meizu_m1721)用于核对本机硬件。屏幕行距、触控、内存和分区边界以本机采集值为准。
