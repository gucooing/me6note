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
| `Security policy loaded: AppleImage4` | AppleImage4 注册了安全策略。此时尚未验证根卷 |
| `apfs_module_start`、`apfs_sysctl_register` | 原包 APFS 扩展开始运行并注册 sysctl |
| `m1721: CPU0 registered, GICv2 enabled` | [ArmCpu](../drivers/ArmCpu/ArmCpu.cpp) 已注册启动核并启用 GICv2。行尾的计数是采样值，单次读数不能证明计时器持续工作 |
| `m1721: XNU ramoops … online` | 已启用内存日志。另看同一行的 `SYSTEM_RESET feature` 判断固件是否报告支持重启 |
| `XNU managed memory 1280 MiB, VM page 16 KiB, TG0=0 TG1=2` | XNU 正在用 16 KiB 虚拟内存页管理 1280 MiB 内存。TCR_EL1 的两个粒度字段都对应 4 KiB 硬件页 |
| `com.apple.AppleFSCompressionTypeZlib load succeeded` | 原包解压扩展已经加载，实际读取压缩文件还需单独确认 |
| `SDCC1 eMMC 61071360 sectors` | 控制器已完成初始化，卡的 EXT_CSD 容量和当前访问区域符合本机 |
| `OS GPT, NXSB and APFS System UUID verified` | XNU 从 eMMC 读回 OS 分区表、容器头和真实系统卷超级块，并核对了对应块的 SHA-256 |
| `SystemOS NXSB and both disk tails verified` | SystemOS 容器起点和两个文件的末块都可读 |
| `disk init=0` | 两个只读 BSD 设备已建立。可比较本行与 CPU0 注册时的计时器计数 |
| `OS registered`、`SystemOS registered` | 两个块设备已调用 `registerService`，仍需检查上层服务 |
| `m1721: IOMedia`、`m1721: AppleAPFSVolume` | 系统已发布相应的磁盘、分区或卷。只有 System 卷 UUID 符合根匹配条件，才可能继续挂载 |
| `Waiting on ... IOMedia` | BSD 正在等待根设备。后续出现 `Got boot device` 表示已完成匹配 |
| `BSD root`、`apfs: mountroot called!` | 内核已选定设备并开始挂载。磁盘编号可能随探测顺序改变 |
| `rootvp not authenticated after mounting` | 挂载和根目录查找成功，挂载后的根卷认证失败。尚未执行 `launchd` |

实机使用 [XNU 2e5aaab](https://github.com/gucooing/me6note/commit/2e5aaab45baff9530f48f1c979f4897e4c589020) 和 [UEFI 9421370](https://github.com/gucooing/me6note/commit/9421370179db2d113f66b8134a59193fd5750bf1)。CPU0 注册和 `disk init=0` 两个采样点的计时器中断计数从 36 增至 87。中断控制器挂接到 CPU 服务后再发布，实屏未出现注册警告。IOStorageFamily 识别了 OS 的 GPT 分区和 SystemOS 的裸容器。APFS 发布两个卷后，[IOFindBSDRoot](../vendor/xnu-8796/iokit/bsddev/IOKitBSDInit.cpp) 按 UUID 选中 `SydneyUpdate20H392.D20D201OS`。`disk2s1`（主设备号 13，次设备号 4）只用于对照该次日志。

### 挂载与认证

[`bsd_init`](../vendor/xnu-8796/bsd/kern/bsd_init.c#L860) 等待 `vfs_mountroot()` 成功，取得 `VFS_ROOT` 并设置根目录后才调用 `FSIOC_KERNEL_ROOTAUTH`。实机停在[该调用的错误分支](../vendor/xnu-8796/bsd/kern/bsd_init.c#L925)，返回 [`EAUTH`（80）](../vendor/xnu-8796/bsd/sys/errno.h)。日志同时报告找不到默认根快照，`booting xid: 0`。OS 的事务号 257 不能用作快照号。与 [Apple XNU 8796 的挂载和认证逻辑](https://github.com/apple-oss-distributions/xnu/blob/xnu-8796.141.3/bsd/kern/bsd_init.c#L857-L930)对比，该段代码仅在 panic 信息中增加了错误码。[启动首个用户进程](https://github.com/apple-oss-distributions/xnu/blob/xnu-8796.141.3/bsd/kern/bsd_init.c#L1078)发生在这之后。

运行 `python scripts/apfs_seal.py` 可在主机复核两个卷。检查器逐一核对容器检查点的描述符和映射块，沿各自的对象映射读取卷标识与快照树。OS 的两个容器检查点 256、257 分别指向卷事务 253、257。两者快照树都为空，均无封印。实屏选择的 257 与第 0 块指向的当前检查点一致。

对于已封印的卷，检查器按事务号读取完整性对象和文件系统树根块，比对树根块的 SHA-256、完整性对象和对应的原包根哈希。该检查只覆盖所读元数据，不验证整棵树或 Apple 签名。下表列出各卷当前检查点的结果。

| 卷 | UUID | 快照数 | 封印与完整性对象 |
| --- | --- | --- | --- |
| OS | `CA538815-24C1-4EB7-9295-4D7B0F5BB9EE` | 0 | 未设置封印位，完整性对象 ID 为 0 |
| SystemOS | `50A2C063-4499-4960-A8ED-EEB276A2B550` | 0 | 已设置封印位，完整性对象 ID 为 1201，树根摘要一致 |

抹除安装和升级安装的 `OS`、`Ap,SystemVolumeCanonicalMetadata`、`SystemVolume` 路径和摘要相同。后两项都标记为需要个性化。原包的 `.mtree` 包含 `digest.db` 和 `mtree.txt`，`.root_hash` 包含目标根哈希。安装时还要生成[签名系统卷](https://support.apple.com/guide/security/signed-system-volume-security-secd698747c9/web)。[Apple 的安装授权](https://support.apple.com/guide/security/secure-software-updates-secf683e0b36/web)绑定设备 ECID 与启动组件。本机使用测试标识和自编译 XNU，无法据此获得 iPhone 的安装授权。

### 其他机型的根卷

下表按各项目公开的实机记录区分根卷格式、读块校验和用户进程启动。判断本机能否继续，关键是同一系统卷能否通过 `FSIOC_KERNEL_ROOTAUTH`。

| 机型 | 公开记录 | 对 m1721 的意义 |
| --- | --- | --- |
| [Pixel 1](https://github.com/joranv1/ios-sailfish/blob/6f27e41ff249f2680540ebe8ee5ab982c5e641c9/README.md#L24-L35) 与 [乐视 Le Max 2](https://github.com/xiaoyang732/ios-lex820/blob/0f466cc88fffdb5311c34925c2ac3ecee5bc2535/README.md#L22-L26) | 同为 D20AP、20H392，项目报告在可写 HFS+ 根卷上运行用户空间 | 能对照系统版本与用户程序，不能验证恢复包 APFS 的封印 |
| [Pixel 6](https://github.com/everettjf/pixel6ios/blob/483cc0e5d38109414245b1b085e33349a485999d/README.md#L17-L21) | GS101 平台，HFSX 根卷上运行 `launchd` 和 SpringBoard | 系统版本相同，根卷格式不同 |
| [小米 A2 Lite](https://github.com/d0pply/unixnu-daisy-ios16/blob/71247e820ff148e39d0eda59af52bdfcfafc6163/docs/ramoops_ios64.txt#L75-L87) | 同为 MSM8953，使用 D22AP。实机日志也显示无默认快照、`booting xid: 0` 和认证错误 80 | 后续出现 `launchd` 日志，不能据此认定原版 APFS 认证成功 |
| [红米 K30 5G](https://github.com/YinCQL/UniXNU-picasso/blob/a8916c9fd0a8713870a5d0a9bf5e33b931d9889c/drivers/NativeUfs/README.md#L30-L37) | NativeUfs 在向调用者返回数据前校验 128 KiB 记录 | 与本机读块校验处于同一层，未证明系统卷具有 Apple 签名的封印 |

[Apple 的 iOS 16.7.16 支持清单](https://support.apple.com/en-us/127113)包含 iPhone 8。本地 IPSW 的 `SupportedProductTypes` 只有 `iPhone10,1` 和 `iPhone10,4`，两种机型的抹除和升级清单均指向 `087-86684-044.dmg`。固件面向这些机型发布，清单没有 m1721 的安装身份。

### 启动文件

[文件检查器](../scripts/apfs_boot_files.py)从 OS 的目录定位文件，读取 `com.apple.decmpfs` 和 `com.apple.ResourceFork`，按类型 4 解压。[安装元数据检查](../scripts/install_metadata.py)从原包 `msys` 读取 `mtree.txt` 和 `digest.db`，按文件路径、inode 和资源分支 ID 匹配。每条摘要最多覆盖 16 KiB，末块补零到 4 KiB 边界。[代码页检查](../scripts/code_directory.py)则按 Mach-O 的 `codeLimit` 截止，末页不补零。两个程序的虚拟地址、段大小和文件偏移均按 16 KiB 对齐。两种检查都在主机执行。

| 路径 | 解压后字节数 | Mach-O 类型 | 安装摘要 | 4 KiB 代码页 |
| --- | ---: | --- | ---: | ---: |
| `/sbin/launchd` | 541,600 | `MH_EXECUTE` | 34 | 127 |
| `/usr/lib/dyld` | 922,912 | `MH_DYLINKER` | 57 | 220 |

[本地预链接](../scripts/storage_prelink.py)选取 D20AP 的 AppleFSCompressionTypeZlib。原包执行段、`IOBSD` 匹配条件、十项注册表和资源分支回调均已核对。类型 4 和 14 都有对应的注册项。实屏确认该扩展加载成功，实际文件解压仅在主机验证。

### 虚拟内存页与代码签名

运行 `python scripts/check_dyld.py --fetch` 可核对 SystemOS 的 `/System/Library/Caches/com.apple.dyld`。检查器沿 APFS 哈希树和物理区段树读取 44 份 ARM64 文件，使用 [libzbitmap](https://github.com/eafer/libzbitmap/tree/2fcb0809f5879697c6f97df8058e9f7b1df96e0d) 解压类型 14 的两个 `dyldlinkedit` 文件和符号文件。

- 逻辑数据共 3,329,294,336 字节，203,204 个 16 KiB 页与 APFS 摘要一致。其中 202,780 页还与 [CodeDirectory](../vendor/xnu-8796/osfmk/kern/cs_blobs.h#L209) 的代码摘要一致。签名区本身不在代码页计数内。
- 42 份子缓存与主缓存的 UUID 和地址表一致。51 段运行时映射位于 `0x180000000–0x22acf8000`，最大滑动量 `0x55304000`，符合 [ARM64 共享区](../vendor/xnu-8796/osfmk/mach/shared_region.h)。2705 个镜像中包含 launchd 直接依赖的 libSystem.B 和 libobjc.A，以及 libdyld、libdispatch 和 libsystem_kernel。
- 启动文件和共享缓存的 CDHash 分别存在于原包的 `StaticTrustCache` 和 `Cryptex1,SystemTrustCache`。主机只核对内容与清单的一致性，不能由此推断系统已获得安装授权或手机已执行文件。

[XNU 8796](../vendor/xnu-8796/bsd/kern/ubc_subr.c#L374) 接受 4 KiB 或当前虚拟内存页大小的代码签名。16 KiB 虚拟内存页兼容启动文件与共享缓存的两种签名粒度。这个条件在加载用户程序时生效，独立于根卷认证。

[映射工具](../scripts/map_storage.py)默认写入 `m1721-vm-page-size=16384`，与显式指定 `--vm-16k` 相同。[arm_init](../vendor/xnu-8796/osfmk/arm/arm_init.c#L395) 在 VM 初始化前选用 [XNU 原生的四项页表映射](../vendor/xnu-8796/osfmk/arm/pmap/pmap.c#L614)。打包器检查所有非空段的虚拟起止地址和内核支持标记。实屏确认 `VM page 16 KiB, TG0=0 TG1=2`，原包解压扩展和 APFS 均可加载。加 `--vm-4k` 可回退到 4 KiB 虚拟内存页进行诊断。切换时可复用预链接文件，需重新映射并打包。

### 定位内核异常

保留第一行异常、末尾寄存器、本次 `kernel.macho`、`storage-input.macho` 和 ADT。[`MACH Reboot`](../vendor/xnu-8796/osfmk/arm64/machine_routines.c#L750) 在内核调用平台重启函数之前输出。判断实际复位还需查看 Android 的上电原因。

`python scripts/map_storage.py --ramoops` 会比对运行中 Android 的模块参数。按[本机内核的分区顺序](https://github.com/meizucustoms/android_kernel_meizu_m1721/blob/38d4f18dec052015e93ee93bdf224ec4beed0fe7/fs/pstore/ram.c#L641-L657)，控制台占 `0x9ff77000–0x9fff7000`，长度 512 KiB，未启用 ECC。[控制台](../vendor/xnu-8796/osfmk/console/m1721_ramoops.h)只向符合原有格式的环形缓冲区追加，不写转储、ftrace、pmsg 或磁盘。若头部无效，保留实屏输出。

[ArmCpu](../drivers/ArmCpu/ArmCpu.cpp) 通过 [PSCI 标准接口](https://github.com/torvalds/linux/blob/v6.12/include/uapi/linux/psci.h#L26-L50)查询固件版本。版本至少为 1.0 且 `PSCI_FEATURES(SYSTEM_RESET)` 返回非负值时，才会安装重启回调，在 `MACH Reboot` 后保留约 15 秒画面，再通过 SMC 请求复位。实机显示 `PSCI version=10000 SYSTEM_RESET feature=-1`，即 PSCI 1.0 报告不支持此操作。内核保留末屏，拍照后长按电源键返回 Android。

Android 恢复后运行 `python scripts/read_console.py`。若已重新生成 ADT，使用 `--adt` 指定原件。[读回工具](../scripts/read_console.py)按本次随机标签筛选 pstore 和 Android 的 `SYSTEM_LAST_KMSG`。

实机已显示 `XNU ramoops … online`。Android 的主电源芯片 SID0 记录了 `KPDPWR_N (Long Power Key hold)` 和硬复位冷启动，两个日志来源都未保留该次输出。Android 内核启用 `CONFIG_QCOM_PRESERVE_MEM`，其[重启流程](https://github.com/meizucustoms/android_kernel_meizu_m1721/blob/38d4f18dec052015e93ee93bdf224ec4beed0fe7/drivers/power/reset/msm-poweroff.c#L284-L322)会另行配置 PMIC 热复位。

读回工具把当前 Android 的 SID0 上下电原因输出到标准错误，标准输出只包含与 ADT 标签匹配的 XNU 日志。跨多次启动回查时，SID0 只代表最近一次复位。

DarwinBoot 采用内核的链接虚拟基址。在安装了 LLVM 的电脑上，将 `$pc` 换成屏幕上的完整十六进制地址。若 `lr` 是 ARM64 函数调用的返回地址，将 `$call` 换成 `lr - 4` 的十六进制结果。

```sh
llvm-symbolizer --obj=.local/artifacts/m1721/kernel.macho --print-address --pretty-print "$pc" "$call"
```

第一行对应故障函数，第二行对应调用者。即使没有源文件行号，也可以结合 `esr` 和 `far` 查明异常类别及访存地址。必须使用同一次构建的符号表，重新链接后地址会变化。

## 设备树与初始化顺序

- Linux 使用的 FDT 保留手机原始启动参数。XNU 的 ADT 由 [m1721.dts](../dts/m1721.dts) 单独生成。GIC 和 TLMM 的 `AAPL,phandle` 与各自的 `phandle` 必须一致。每个 `interrupt-parent` 应能指向唯一的控制器，`interrupts` 长度须符合该控制器的 `#interrupt-cells`。
- 独立内核没有预链接的原机扩展。[启动代码](../vendor/xnu-8796/osfmk/kern/startup.c)先运行 `SYSCTL`，然后执行 `PE_init_iokit`，最后才进入 `EARLY_BOOT`。CoreCrypto 在 `SYSCTL` 末尾注册，供 [IOPlatformExpertDevice](../vendor/xnu-8796/iokit/Kernel/IOPlatformExpert.cpp) 根据 `/chosen` 的两个测试标识生成平台 UUID。
- 预链接内核由 `InitIOKit` 读取扩展清单，加载原包 CoreCrypto。`ConfigureIOKit` 调用前必须已有密码学回调和内核随机数生成器。两种模式都要求完整启动自检。
- [设备树检查器](../scripts/check_board.py)对照 D20AP 的 DeviceTree 和恢复清单，检查启动类型、摘要算法、平台字段和系统版本。每次生成新 ADT 都使用独立的 8 字节本地随机数，将 SHA-384 摘要放入唯一的 `/chosen/manifest-properties/BNCH`。
- [映射工具](../scripts/map_storage.py)核对 `SystemVolume` 的 SHA-384，提取 `isys` 的 208 字节载荷到 `/chosen/system-volume-auth-blob`。[打包器](../scripts/pack_firmware.py)为固件、内核和指定恢复组件生成本地清单，`boot-manifest-hash` 为清单的 SHA-384。该清单没有 Apple 签名，`system-trusted` 保持为 0。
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
| `0xa8000000–0x100000000` | 1408 MiB 内存池。DarwinBoot 申请连续的 1280 MiB，余下 128 MiB 供对齐和固件分配 |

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

- [Orange Pi 5 的 RK3588 移植](https://github.com/Ken-u/UniXNU-orangepi5/blob/729ba25f4d67225ff3853ba1e435b95af97e59e3/porting.toml#L113-L133)提供了按 UEFI 最大连续空闲区选择窗口的方法。m1721 的 XNU 8796 只管理一段连续内存。
- [Reno11 的 MT6896 移植](https://github.com/daoli886/UniXNU-pjh110/blob/45293110c53d3518eae0d8234d35f2060599677b/porting.toml#L17)记录了缺少 SystemOS 时 dyld 找不到 libSystem 的现象。本项目按 D20AP 的 UUID 独立检查共享缓存。
- [Galaxy S9 的 Exynos 9810 移植](https://github.com/Scion-Project/scion-starlte/blob/ed8ee70146a311e196085aaf62a0c598cd65fa77/README.md#L376-L396)提供了实屏和保留内存日志的对照方法。两款手机的复位控制器和日志区地址各不相同。
- [UniXNU 的根卷检查](https://github.com/UniXNU/UniXNU/blob/259c9acd044f58fecffc9ff9d530de89bfdf34a5/scripts/check-original-apfs-root-checkpoints.py#L74-L79)区分了挂载成功和认证失败。[小米 6 构建配置](https://github.com/BLA-J/unixnu-sagit-build)与本机使用同一份 iPhone10,1 恢复包。
- [vince](https://github.com/zjh3215588/unixnu-vince)用于对照同芯片的启动和显示。[m1721 的 postmarketOS 配置](https://github.com/ReMeizu/meizu-m1721-pmaports)与 [Android 板级配置](https://github.com/meizucustoms/android_device_meizu_m1721)用于核对硬件。屏幕行距、触控、内存与分区边界以本机采集值为准。
