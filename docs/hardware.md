# m1721 硬件与启动判据

适用范围为 3 GiB / 32 GB 版魅蓝 Note 6，TCL HX8399C 屏幕，FocalTech 触控。其他内存容量、换屏机和不同触控批次需要重新核对地址与驱动绑定。下文的地址区间均包含起点，不包含终点。

## 识别实机启动阶段

原生镜像为 `out/m1721-xnu-ram.img`。LK 解压后运行 [M6NATIVE 入口](../firmware/entry.S)，UEFI 通过 [DarwinBoot](../drivers/DarwinBoot/DarwinBootPkg/Driver/M1721Boot.c) 读取 `KERNEL` 与 `KERNEL.ADT`。Android 的 ADB 在这条路径上不可用。请以屏幕输出为准，后续清屏可能覆盖早期标记。

| 实机信号 | 能确认的步骤 |
| --- | --- |
| 左上角有 1 至 4 条品红色横条 | 固件启动失败。按横条数依次检查内存盘、FAT、加载协议、载荷加载 |
| 右下角绿色方块 | [固件交接入口](../drivers/DarwinBoot/DarwinBootPkg/Driver/Entry.S)即将关闭 MMU |
| 绿色右侧出现白色方块 | XNU 进入 [`start_first_cpu`](../vendor/xnu-8796/osfmk/arm64/m1721_entry.s)，读到视频参数 |
| `zone_init`、`KDP` 等内核文字 | XNU 已建立早期映射，[文字控制台](../vendor/xnu-8796/osfmk/console/video_console.c)在工作 |
| `m1721: corecrypto and kernel PRNG registered before IOKit` | 源码构建的 CoreCrypto 已执行启动自检，内核已检查随机数生成器和所需回调 |
| `m1721: prelinked corecrypto and kernel PRNG registered` | 原包 CoreCrypto 已通过内核注册检查，IOKit 可以开始计算平台 UUID |
| `IONVRAM.cpp`、`IONVRAMCHRPHandler` | IOKit 已读到设备树并解析内存中的 NVRAM 数据 |
| `m1721: CPU0 registered, GICv2 enabled` | [ArmCpu](../drivers/ArmCpu/ArmCpu.cpp) 已注册启动核并启用 GICv2。行尾的计数是采样值，单次读数不能证明计时器持续工作 |
| `SDCC1 eMMC 61071360 sectors` | 控制器已完成初始化，卡的 EXT_CSD 容量和当前访问区域符合本机 |
| `OS GPT, NXSB and APFS System UUID verified` | XNU 从 eMMC 读回 OS 分区表、容器头和真实系统卷超级块，并核对了对应块的 SHA-256 |
| `SystemOS NXSB and both disk tails verified` | SystemOS 容器起点和两个文件的末块都可读 |
| `disk init=0` | 两个只读 BSD 设备已建立。可比较本行与 CPU0 注册时的计时器计数 |
| `OS registered`、`SystemOS registered` | 两个块设备已调用 `registerService`，仍需检查上层服务 |
| `m1721: IOMedia`、`m1721: AppleAPFSVolume` | 系统已发布相应的磁盘、分区或卷。只有 System 卷 UUID 符合根匹配条件，才可能继续挂载 |
| `Waiting on ... IOMedia` 或 `Still waiting for root device` | BSD 正在等待满足条件的根设备。挂载系统卷并执行 `launchd` 后才能确认进入 iOS 用户空间 |

实机已确认 CoreCrypto 自检、CPU0 注册和只读磁盘初始化成功。计时器中断从 1 增至 122。屏幕显示 `/dev/m6os` 和 `/dev/m6systemos` 都已上线，随后等待的 UUID 与原版 APFS System 卷一致。

若末屏显示 `Failed to mount root device`，检查 [IOFindBSDRoot](../vendor/xnu-8796/iokit/bsddev/IOKitBSDInit.cpp) 的等待条件。本机在 `IOService::waitForService` 超时后触发 panic，尚未拿到根卷对应的 IOKit 服务。若匹配条件显示 `Apple_HFS`，应检查本次 ADT 的 `/chosen/root-matching`。

### 定位内核异常

保留屏幕上第一行异常、末尾寄存器和这次运行的未剥离 `kernel.macho`。`MACH Reboot` 表示内核请求重启。若画面停留，长按电源键返回 Android。

DarwinBoot 采用内核的链接虚拟基址。在安装了 LLVM 的电脑上，将 `$pc` 换成屏幕上的完整十六进制地址。若 `lr` 是 ARM64 函数调用的返回地址，将 `$call` 换成 `lr - 4` 的十六进制结果。

```sh
llvm-symbolizer --obj=.local/artifacts/m1721/kernel.macho --print-address --pretty-print "$pc" "$call"
```

第一行对应故障函数，第二行对应调用者。即使没有源文件行号，也可以结合 `esr` 和 `far` 查明异常类别及访存地址。必须使用同一次构建的符号表，重新链接后地址会变化。

## 设备树与初始化顺序

- Linux 使用的 FDT 保留手机原始启动参数。XNU 的 ADT 由 [m1721.dts](../dts/m1721.dts) 单独生成。GIC 和 TLMM 的 `AAPL,phandle` 与各自的 `phandle` 必须一致。每个 `interrupt-parent` 应能指向唯一的控制器，`interrupts` 长度须符合该控制器的 `#interrupt-cells`。
- 独立内核没有预链接的原机扩展。[启动代码](../vendor/xnu-8796/osfmk/kern/startup.c)先运行 `SYSCTL`，然后执行 `PE_init_iokit`，最后才进入 `EARLY_BOOT`。CoreCrypto 在 `SYSCTL` 末尾注册，供 [IOPlatformExpertDevice](../vendor/xnu-8796/iokit/Kernel/IOPlatformExpert.cpp) 根据 `/chosen` 的两个测试标识生成平台 UUID。
- 预链接内核由 `InitIOKit` 读取扩展清单，加载原包 CoreCrypto。`ConfigureIOKit` 调用前必须已有密码学回调和内核随机数生成器。两种模式都要求完整启动自检。
- 诊断镜像 `out/m1721-darwin-ram.img` 使用独立的 4 MiB 卷。只有它会通过 Linux 回传 `ro.boot.m6uefi`。首字段 `6d172101` 表示[交接程序](../probe/darwin.S)通过参数检查，后五个字段依次是物理基址、内存长度、ADT 长度、视频地址和计时器频率，均为十六进制。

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

SDCC1 的 SDHCI 寄存器位于 `0x07824900`，MCI 核心位于 `0x07824000`，总线宽度为 8 位。eMMC 共 61,071,360 个 512 字节扇区。GPT 有 55 个分区，`boot` 为 p21、32 MiB，`recovery` 为 p22、64 MiB。Fastboot 的下载上限不能用作分区大小。固件只暴露只读内存卷，项目未配置 eMMC 写入。

[原包检查](../scripts/check_board.py)按 D20AP 恢复清单定位文件。[磁盘解析器](../scripts/root_volumes.py)沿容器对象映射找到活动卷，核对事务号、对象 ID 和 System 角色。根匹配使用卷 UUID `CA538815-24C1-4EB7-9295-4D7B0F5BB9EE`。下表中的 LBA 相对于各自的镜像。

| 清单项 | 容器位置 | 4096 字节块数 | 容量 |
| --- | --- | --- | --- |
| `OS` | UDIF 展开后的 GPT 磁盘，从 LBA 34 开始 | 1,339,904 | 5,234 MiB |
| `Cryptex1,SystemOS` | 镜像起点 | 669,696 | 2,616 MiB |

两份文件合计 8,231,355,904 字节，包括 OS 的主备 GPT。内置存储 p55 从 LBA 12,189,696 开始，长 48,881,631 个扇区。文件位于 Android 的 ext4 上。每次重启前先运行[映射工具](../scripts/map_storage.py)，避免复用已移动的文件位置。

- [FIEMAP 工具](../scripts/m1721_fiemap.c)以只读方式打开文件和 p55，拒绝空洞、共享块、延迟分配、未写入区段和异常标志。主机检查文件完整覆盖、扇区边界及两个文件之间的重叠。
- [ADT 映射](../scripts/disk_maps.py)按文件顺序记录逻辑扇区、分区内相对扇区和数量，随后是每 128 KiB 的 SHA-256。末块只计算实际长度。内核先核对整份摘要表，再按需核对每个读取块。
- [SDCC1](../vendor/xnu-8796/bsd/dev/m1721_sdcc.c)使用轮询 PIO，识别时为 400 kHz，传输为 8 位高速 SDR。仅设置易失的总线宽度和时序。数据读取限制在 p55。[磁盘驱动](../vendor/xnu-8796/bsd/dev/m1721_disk.c)为 BSD 和 [IOKit 块设备](../drivers/M1721Block/M1721Block.cpp)提供同一个受锁保护的只读接口。加载原包 IOStorageFamily 后，驱动先核对基类、父类和实例大小，再注册两个设备。写入、格式化和解除映射请求均拒绝。

除 `userdata` 外的 54 份分区副本均已核对摘要。临时启动后，`aboot`、`boot`、`recovery` 的 SHA-256 与备份一致。整盘在线分块副本不保证所有可写分区处于同一时刻，未包含 RPMB。未验证分区恢复写入。

## 参考资料

[同芯片 daisy 的 iOS 16 移植](https://github.com/d0pply/unixnu-daisy-ios16)和 [vince](https://github.com/zjh3215588/unixnu-vince)用于对照启动、显示和内核构建。[m1721 的 postmarketOS 配置](https://github.com/ReMeizu/meizu-m1721-pmaports)与 [Android 板级配置](https://github.com/meizucustoms/android_device_meizu_m1721)用于核对本机硬件。屏幕行距、触控、内存和分区边界以本机采集值为准。
