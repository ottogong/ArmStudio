# 在 Windows 本机复验 Linux 计算入口

验收工具从固定 Git 提交提取程序和内置实验，放进只读光盘，在 QEMU TCG 模拟的 x86-64 机器上启动 Ubuntu 24.04。它不需要管理员、WSL、硬件虚拟化驱动或远程账户。客机只配置本地回环接口，使用临时系统盘写层，没有显示器或共享主机目录。引导介质采用 cloud-init 的本地 NoCloud 方式。[NoCloud 说明](https://docs.cloud-init.io/en/latest/reference/datasources/nocloud.html)

在源码根目录运行以下 PowerShell 命令。将 `$sevenZip` 指向机器上已有的完整 7-Zip 程序（本次为 26.01，使用 NSIS、QCOW、GPT 和 ext 格式）。它把 QEMU 解压到临时目录，再从同一份 Ubuntu 盘的引导分区读取内核。启动参数跳过等待网卡的系统服务。首次加 `--download` 获取五份公开文件，之后可离线使用缓存。每次使用前都按锁定摘要校验。请为每次运行选用新的日志文件名。

```powershell
$sevenZip = 'C:\Program Files\7-Zip\7z.exe'
$cache = Join-Path $env:TEMP 'ArmStudio-linux-QA-binaries'
$python = '.\.venv\Scripts\python.exe'
& $python -B checks/linux_compute_vm.py --sevenzip $sevenZip --cache $cache --download --ref 4dcb94d --mode both --log "$env:TEMP\arm-linux.log" --report "$env:TEMP\arm-linux.json"
```

基线运行 `checks/minimal_compute.py`，覆盖 V2 构型直线、标准输入输出进程的控制与反馈、外部 Python 会话、V1 路点试走、读取标准输入的工程脚本及带记录执行。增量运行 V2 的 30°/95° 局部切向量查询，在同一 JSONL 进程中依次读取、步进、探测、复核和关闭，并从原始软件串口回环记录读取编码器角差。报告给出各自受测提交、内核、glibc、实际运行数据和串口日志摘要。

复现修复前的问题可分别选 `--ref 89da5c83 --mode baseline` 和 `--ref 13cb561 --mode incremental`。前者的构型直线与后者的局部查询在载入 J1 时就退出。Linux 的 MuJoCo 原生探针读到关节类型 3（hinge）、有效限位标志 1 和正确范围。NumPy int32 与 pybind 枚举在容器中的相等判断却报告不相等，同版本 Windows 的该判断通过。`4dcb94d` 统一用整数类型编号查询。原始失败及 Windows 对照见两份旧提交记录。

`4dcb94d` 的两组验收在同一次启动内完成，从启动到关机 296.44 秒。客机报告 Ubuntu 24.04.5 LTS、内核 6.8.0-151-generic、glibc 2.39 和 CPython 3.12.3，仅有 `lo` 网络接口，未设置 X11 或 Wayland 显示变量。

| 核对项目 | Linux 实测 |
| --- | --- |
| V2 构型直线 | 11 个端面世界坐标与独立解析解的最大距离为 1.42 × 10⁻¹⁶ m |
| V1 路点试走 | 806 个采样。第 401 个物理步、0.802 s 首次检测到方块 marker 与 palm 接触 |
| 脚本与录制 | 输入同一行中文和同一目标角，直接执行、记录执行和 100 步进程反馈吻合，J1 为 0.5717003553 rad |
| 30° / 95° 局部映射 | J1 世界切向量为 (−6.192219, 2.031799, 0)，J2 为 (−3.574225, −2.502699, 0) mm/°。独立解析差值小于 10⁻¹⁵ mm/° |
| 持续进程 | 第 87 步、0.174 s 查询端面和局部映射，查询前后的关节反馈、速度、驱动、世界坐标和时钟逐字段一致，随后正常关闭 |
| 编码器历史 | 软件回环样例内读取 21 个新鲜观察和 1 个陈旧观察，每轴分别有 21 个有效角差，未打开设备 |

此复验覆盖 x86-64 Linux 计算入口。墙钟耗时包含软件模拟 CPU 与系统启动，适用于判断验收需要预留的时间。完整结果与依赖路径 · 实际客机启动、运行和关机日志

## 手柄输入带、关节识别与离线路线图

可用同一份缓存复验 `e1373ed` 的日常操作。请继续使用上面的 `$python`、`$sevenZip`、`$cache`。此项会在 Windows 和 Linux 打开相同提交的 R2、位姿教学台和纯双滑台，因此宿主解释器也需要项目的 NumPy 与 mujoco-core。

```powershell
& $python -B checks/linux_compute_vm.py --sevenzip $sevenZip --cache $cache --ref e1373ed --mode daily --log "$env:TEMP\arm-linux-daily.log" --report "$env:TEMP\arm-linux-daily.json" --html "$env:TEMP\Linux双路线.html"
```

客机先运行 `python tools/compute_console.py tape`，用包内键盘录像驱动 V2 动力学。随后用 `--cspace --compare-paths --samples 10001` 输出关节直线、端面直线的全量 JSON 与 CSV，通过 `python -S tools/compute_console.py chart` 仅用标准库生成单文件 HTML。检查从 HTML 读取实际写入的角度、世界坐标、进度和碰撞标志，与同一条路线的原始逐点记录比对。另做 31+31 点的小图，通过虚拟串口取回同一份 HTML 字节。

这次验收从启动客机到取回结果用了 512.78 秒。以下数值来自提交 `e1373ed`，验收范围为软件输入、无显示物理计算和图表文件生成。完整数据 · Linux 启动与关机日志 · 打开 Linux 生成的小图

| 测试 | 实际观察 |
| --- | --- |
| R2 主动与被动关节 | 构型图取 J1/J2。夹指目标 4 mm，250 步后主动夹指为 4.0000000003 mm，被动夹指为 3.9999999812 mm。单独驱动被动夹指会报错。 |
| 其他机构 | 七轴位姿台选 yaw/pitch，能查构型点，尝试平面逆映射会提示两轴不平行。纯双滑台会提示缺少转轴。三种机构的类型分类和选轴在两系统一致，可比较的端面和夹指读数差为 0 m。 |
| 软件手柄输入 | 41 个键盘输入帧全部消费，633 个 2 ms 物理步，其中 398 步处于使能阶段。末态 J1 反馈 0.75352049 rad，J2 反馈 1.53574582 rad。 |
| 大路线及图表 | 两条路线各 10,001 点。CSV 共 20,002 行数据，HTML 内嵌 20,002 点，均逐点匹配客机原始 JSON。相同进度到一半时，两个端面相距 123.76158743 mm。 |

## 计算程序突然退出时

普通 `--script` 就在启动它的计算进程内执行。F5 和 `--record` 会另开脚本工作进程。Linux 上的后两种入口在执行用户代码前建立监视，通过两个内核进程描述符（pidfd）观察宿主和脚本。如果宿主先退出，监视进程向这个脚本发出终止信号。即使脚本正在计算、占用 Python 解释器锁或持有工程文件锁，也无需脚本配合。脚本自己明确启动的其他程序有独立的寿命。宿主被强制终止时，旧记录可能只写到最后一个完整事件，不会补写“脚本完成”。[Linux 的 pidfd_open](https://man7.org/linux/man-pages/man2/pidfd_open.2.html) · [通过描述符发信号](https://man7.org/linux/man-pages/man2/pidfd_send_signal.2.html)

若系统缺少 pidfd 接口或禁止程序使用它，启动日志会提示降级为 Python 等待线程，记录中会出现 `worker_lifetime`。这种情况下，仍占用解释器锁的原生运算须先释放该锁。旧版 `99cb825` 的实测中，普通 Python 忙循环在宿主退出后 143 ms 结束，两个持有解释器锁的脚本在 1.5 秒观察窗后仍锁住测试文件。其中持续求和的脚本又消耗了 1.64 秒 CPU 时间。旧版真实客机对照

修复版 `141185d` 在相同 Ubuntu 环境以普通账号 `nobody`（UID 65534）复测。宿主被强制关闭后，普通 Python 忙循环、原生等待、原生求和分别在 134、125、109 ms 内退出，三者都释放了文件锁，内核记录的结束信号均为 9。脚本另启的独立程序仍能完成；由短命线程启动脚本时，该线程先结束，脚本仍能完成 0.04 s 的仿真。所有本次试验创建的进程最终均已退出。这些时间是这一次 QEMU 软件模拟运行的观察值。修复版结果 · 完整客机串口日志

`stdio` 服务直接使用调用方的标准管道，按顺序处理已接收的完整请求，每条 `step` 最多 10,000 步。自 `a4ede88` 起，Linux 服务发现标准输出管道的所有读端都已关闭，会在下一个 32 步分组前退出。单个正在执行的物理步会先完成。只关闭请求端时，只要回复端仍有读取者，服务就会完成已收到的请求并返回结果。想保存现场时，请显式 `close` 并读取确认。[步进协议与保存时机](无渲染本地进程接口.md) · [Linux 对管道写端 POLLERR 的定义](https://man7.org/linux/man-pages/man2/poll.2.html)

在 `141185d` 的客机内，调用方分别在空闲、发送半行请求和已开始 300 步计算时退出，三个服务均以 0 退出，均未生成现场文件。这个版本在回写处检查断管，在途计算从调用方退出到服务结束用了约 4.46 s。正常流程中，独立的 Python `-S` 进程只复制 `step_client.py`，通过服务计算 5 步、取得秩为 2 的局部映射，并在结束时拿到 2,450 字节的现场文件。[Python 标准库客户端](Python标准库步进客户端.md)

在同一次断网 Ubuntu 启动中，以 UID 65534 分别运行旧版 `141185d` 和新版 `a4ede88`。向 V2 发送 600 步，观察到服务正在使用 CPU 后只关闭回复读端，保持请求写端打开。旧版断开后又耗用 11.787 秒 CPU、11.802 秒墙钟；新版为 1.2453 秒 CPU、1.2312 秒墙钟。两次均以 0 退出。数值包含这台软件模拟客机内的进程退出开销。实际 A/B 结果 · 客机原始日志

| 调用方的实际操作 | 新版服务的结果 |
| --- | --- |
| 保留一个复制的回复读端，关闭请求输入 | 完整读回 321 步、0.642 s 仿真，没有请求保存现场。 |
| 将管道容量设为 4 KiB，服务在写回 60,000 字节的 ID 时被慢读端阻塞 | 恢复读取后收到完整 ID 与 70 步结果，后续 `close` 确认并保存现场。 |
| 同样的阻塞状态下关闭读端 | 服务以 0 退出，尚未处理的 `close` 没有生成现场。 |
| 把标准输出重定向到普通文件，或由 Python 提供 `BytesIO` | 文件收到 65 步结果并正常保存现场，内存流收到 66 步结果。 |

在上文的 Windows 缓存环境执行以下命令，即可复验脚本与标准管道的进程寿命。

```powershell
& $python -B checks/linux_compute_vm.py --sevenzip $sevenZip --cache $cache --ref 141185d --mode lifetime --log "$env:TEMP\arm-linux-lifetime.log" --report "$env:TEMP\arm-linux-lifetime.json"
& $python -B checks/linux_compute_vm.py --sevenzip $sevenZip --cache $cache --ref a4ede88 --mode pipe-close --log "$env:TEMP\arm-linux-pipe.log" --report "$env:TEMP\arm-linux-pipe.json"
```

宿主输入包括 QEMU Windows 构建（SHA-512）、Canonical Ubuntu Minimal amd64 云镜像（SHA-256），以及 PyPI 的 Linux 版 `mujoco-core==4.1.0`、`numpy==2.5.5` 和制盘工具 `pycdlib==1.23.0`（SHA-256）。制盘工具仅在宿主读取，客机的独立 Python 环境只装两份计算 wheel。公开下载地址和精确哈希随[验收脚本](../checks/linux_compute_vm.py)固定。[QEMU 发布方列出的 Windows 构建](https://www.qemu.org/download/#windows) · [Windows 构建摘要](https://qemu.weilnetz.de/w64/2025/qemu-w64-setup-20250826.sha512) · [Canonical 镜像摘要](https://cloud-images.ubuntu.com/minimal/releases/noble/release-20261203/SHA256SUMS) · [MuJoCo 核心包](https://pypi.org/project/mujoco-core/4.1.0/#files) · [NumPy](https://pypi.org/project/numpy/2.5.5/#files) · [pycdlib](https://pypi.org/project/pycdlib/1.23.0/#files)
