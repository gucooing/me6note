# 魅蓝 Note 6 实机记录

2026 年 12 月 31 日，设备代号为 `m1721`，运行 LineageOS 20 和 Linux 4.9.273。仅验证了手头这台 3 GiB / 32 GB 版本。换屏、不同触控芯片或 4 GiB 版本需重新采集。

## 启动测试

每次临时启动均使用这台手机自身的 Android 内核、内存盘和内附 DTB。电脑执行了四次 Fastboot 内存启动和一次普通重启。没有将测试镜像写入分区。

| 实验 | 实测结果 | 能说明什么 |
| --- | --- | --- |
| 在启动参数中加入随机标记 | `ro.boot.m1721probe` 命中预期值，系统启动完成 | 当前引导器能执行临时镜像 |
| ARM64 入口测量 | `40080000-43400000-0124f800-00000001-80000000` | 测试代码先运行，然后进入 Linux |
| 读取 MDP5 扫描输出 | 附加值为 `90001000-07800438-00000ca8-0002243f-00020001` | 已从寄存器读到开机缓冲区和行跨度 |
| 48 行测试色带 | `ro.boot.m6bar=00000001`，Android 启动完成 | 三个色段及末尾的抽样字节读回为 `0xff`，执行了恢复原像素的代码。尚未目视确认色序 |
| 普通重启 | `sys.boot_completed=1`，三个标记均为空 | `aboot`、`boot`、`recovery` 的 SHA-256 与备份一致，ADB 为 `uid=2000` |

`fastboot oem device-info` 报告普通解锁开启、关键分区解锁关闭。Fastboot 同时报告 `secure=yes`。`getvar max-download-size` 为 512 MiB，表示下载缓冲区限制。`getvar partition-size:boot` 和 `partition-size:recovery` 均为空，不能用下载限制推算分区大小。

## 物理地址与显示

| 项目 | 数值 | 来源 |
| --- | --- | --- |
| ARM64 入口 / FDT | `0x40080000` / `0x43400000` | 临时程序读取自身地址及入口 `x0` |
| 计时器 / 执行级别 / MPIDR 低 32 位 | 19.2 MHz / EL1 / `0x80000000` | `CNTFRQ_EL0`、`CurrentEL` 和 `MPIDR_EL1` |
| 测试时 Linux 入口 | `0x40280000` | 2 MiB 前缀之后，内核代码地址由 `/proc/iomem` 核对 |
| 原始 initrd | `[0x43600000, 0x4374a1f9)` | 运行时 FDT 的 `/chosen`，换镜像会变 |
| 两段 DRAM | `[0x40000000, 0x80000000)`、`[0x80000000, 0x100000000)` | 运行时 FDT，内附 DTB 的 memory 初始为零 |
| 开机画面保留区 | `[0x90001000, 0x91400000)` | 运行时 FDT |
| 开机扫描输出 | `[0x90001000, 0x905efc00)` | MDP5，1080 × 1920，每行 3240 字节，24 bpp |
| 源格式 / 解包顺序 | `0x0002243f` / `0x00020001` | [LK MDP5 源码](https://github.com/msm8916-mainline/lk2nd/blob/main/platform/msm_shared/mdp5.c)和实测寄存器 |
| Android fb0 | 32 bpp，每行 4352 字节 | Android 显示驱动初始化后读取 |
| Android pstore | `[0x9ff00000, 0xa0000000)` | 运行时 FDT 与内核日志 |

CPU 共两个簇，亲和性编号为 0–3 和 0x100–0x103。PSCI 使用 SMC。GICv2 分发器和 CPU 接口分别位于 `0x0b000000` 和 `0x0b002000`，各占 4 KiB。Linux 实际中断号为计时器 20、SDCC1 155、MDSS 104，触控使用 GPIO 65。XNU 路径还没有中断实测。

显示屏为 TCL HX8399C，60 Hz。触控驱动 `fts_ts` 实际绑定 `3-0038`，对应 QUP3 `0x078b7000`、400 kHz，复位 GPIO 64，中断 GPIO 65。设备树也声明了 Goodix 和 Synaptics 候选，不能据此判断实装型号。触控电源引用 PM8953 L6 和 L10，Home 键使用 GPIO 141。

## 备份与恢复

主备 GPT 头和条目 CRC 一致。eMMC 共 61,071,360 个 512 字节扇区。`boot` 为 p21，32 MiB。`recovery` 为 p22，64 MiB，内有 TWRP。`system` 为 p54，4 GiB。`userdata` 从 LBA 12,189,696 开始，长度为 48,881,631 扇区。Fastboot 所报该分区大小比 GPT 小 17,000 字节，原因未确认。本项目没有配置写入 `userdata` 的入口。

保存在项目外的设备专属救砖材料包含前 54 个分区与两份 GPT。所有 54 个镜像均已与手机端二次读取的哈希比较。另有整个 `mmcblk0` 的在线分块副本，包含 `userdata` 和未分配空间，未采集 RPMB。Android 运行期间可写分区可能变化，不能视作同一时刻的文件系统快照。

正常 Fastboot 和内存启动已验证。尚未验证 TWRP 自身能否启动，也没有尝试 EDL 写回。硬砖恢复取决于设备状态，并需要匹配的加载器和工具。参见 [Qualcomm QDL](https://github.com/qualcomm/qdl)。切勿把本机校准分区、设备树或启动镜像发布到 Git。

## UEFI 实机结果

2026-12-31 已在公开 GitHub Actions 构建并校验 UEFI FD。`fastboot boot` 能接受 m1721 UEFI 测试镜像。实机照片随后显示 `DxeCore.pdb` 和 `UniXNURamDiskDxe.pdb` 的调用栈，说明 SEC、DXE Core 和 RAM-disk 驱动都已经执行。异常为二级页表转换错误，FAR 指向固定的 `0xA70FF000` payload mailbox。修复版已把该页加入保留内存映射并重新构建。首次修复版测试后没有回 Android，屏幕状态待补充确认。强制重启后 Android 正常启动时，`aboot`、`boot`、`recovery` 哈希保持不变。
