# 从自己的 Python 程序运行 ArmStudio

上层如果使用 PowerShell、C 或其他语言，可以用[本地标准输入输出接口](无渲染本地进程接口.md)逐条发送角度和物理步数。每条请求都会返回该步反馈。

## 用独立 Python 建立最小计算环境

从 ArmStudio 源码目录或便携版根目录运行。计算环境需要 MuJoCo 核心包与 NumPy。下列 Windows 命令使用独立安装的 CPython 3.15，环境建在临时目录。若该目录已用于其他虚拟环境，请换一个新目录。[固定依赖版本](../tools/requirements-headless.txt) · [MuJoCo 安装说明](https://mujoco.readthedocs.io/en/stable/python.html#installation)

```powershell
$envRoot = Join-Path $env:TEMP "armstudio-compute-env"
py -3.15 -m venv $envRoot
$computePython = Join-Path $envRoot "Scripts\python.exe"
& $computePython -m pip install --only-binary=:all: -r tools/requirements-headless.txt
& $computePython -B -X utf8 checks/minimal_compute.py
```

**本机实测**使用 CPython 3.15.2、MuJoCo 核心包 4.1.0 和 NumPy 2.5.5，环境中只有这两个运行包及 pip。V2 几何的 11 个采样点与独立平面公式的最大误差小于 2×10⁻¹⁶ m。外部 Python、标准输入输出协议、普通脚本和带日志的脚本在相同目标下推进 100 步，得到相同反馈与端面位置。V1 路点走完 805 步，首次几何接触在 0.802 s。专项检查把工程复制到临时目录，可将 `--report 输出.json` 加到最后一行保存读数。实测数据

**Linux x86-64 复跑**可在带 Python venv 的 Linux 系统或 CI 中使用下面命令，无需启动显示服务器。`4dcb94d` 已在断网的 Ubuntu 24.04.5、Linux 6.8.0-151、glibc 2.39、CPython 3.12.3 上实跑，环境中只有 NumPy 和 mujoco-core 两份发行包。V2 正解、步进、外部 Python、V1 路点、工程脚本及录制均通过。较旧提交曾将正常的 MuJoCo 转轴拒为无效，Linux 用户请使用含该修复的源码。[Linux 实测和复验命令](Linux无显示虚拟机复验.md) · [MuJoCo 核心包发行文件](https://pypi.org/project/mujoco-core/4.1.0/#files)

```bash
python3.12 -m venv /tmp/armstudio-compute-env
PY=/tmp/armstudio-compute-env/bin/python
"$PY" -m pip install --only-binary=:all: -r tools/requirements-headless.txt
"$PY" -B -X utf8 checks/minimal_compute.py
```

迁移个人工程时请保留模型 XML、网格与 `.waypoints.json` 的原始字节。路点按文件指纹核对模型，文本工具转换 XML 换行也会改变指纹。仓库中附有路点的 V1 和 R2 模型已固定检出换行。自己编写的脚本如果调用相机、视觉或串口，还需要对应组件。

## 使用便携版

要从桌面已保存的时刻接手，可用 `with open_project(project, checkpoint="checkpoints/运动中.armstate") as arm:`。用 `from studio.headless import save_checkpoint` 导入保存函数，调用 `save_checkpoint(arm, 新文件路径)` 保存完整动力学现场；文件必须是新的，原工程和输入现场保持不变。[从桌面接手再返回的操作方法](无渲染本地进程接口.md)

在 ArmStudio 便携目录打开 PowerShell，运行随包的外部脚本。默认打开 V2 双轴裸臂，查询 21 个构型，再在路径采样通过时推进 100 个固定物理步。终端打印实际关节反馈、末端世界坐标和仿真秒。

```powershell
.\runtime\python.exe -B -X utf8 .\tools\headless_example.py
.\runtime\python.exe -B -X utf8 .\tools\headless_example.py "D:\机械臂实验\我的双轴工程" --steps 250
```

自己的脚本可以放在工程之外。用 ArmStudio 便携目录中的 `runtime\python.exe` 启动时，解释器已包含 `studio` 模块。源码开发环境使用 `.venv\Scripts\python.exe`。如果外部脚本位于另一个目录，可在启动它的 PowerShell 中先执行 `$env:PYTHONPATH = (Resolve-Path .).Path`，其中当前目录应为含 `studio` 的 ArmStudio 根目录。[可运行例程](../tools/headless_example.py)

```python
import json
import os
from math import radians

os.environ["MUJOCO_GL"] = "disable"  # 专用计算进程，在首次加载 MuJoCo 前设置
from studio.headless import open_project, advance_steps, snapshot, freeze

with open_project(r"D:\机械臂实验\我的双轴工程\project.json") as arm:
    space = freeze(arm)
    goal = [radians(40), radians(95)]  # V2 工程，依次对应 J1、J2
    path = space.line(space.start, goal, samples=81)
    if all(not p["blocked"] for p in path["samples"]):
        arm.set_target("J1", goal[0])
        arm.set_target("J2", goal[1])
        advance_steps(arm, 100)
    print(json.dumps(snapshot(arm), ensure_ascii=False))
```

| 调用 | 结果 |
|---|---|
| `open_project(path)` | 打开目录或 `project.json`，返回现有的 `Session`。新会话从暂停状态开始，退出 `with` 时关闭，包括块内抛出异常的情况。禁用图像渲染的设置属于这个会话 |
| `advance_steps(arm, n)` | 同步推进非负整数个物理步，暂停时同样有效。0 步保持原时刻。每步时长为 `arm.dt` 秒，程序可分批推进并在批次间读取结果 |
| `advance_batch(arm, n, cancelled=stop)` | 返回实际完成的物理步数。每步开始前检查一次 `threading.Event`、`multiprocessing.Event` 或无参数函数。收到取消时保留最后一个完整物理步，可读取反馈或继续步进。取消函数自身的异常传回调用方 |
| `snapshot(arm)` | 返回 `time_s`、`joints_rad`、`tip_world_m`。默认读 J1 和 J2 的反馈角。其他命名可传 `snapshot(arm, names=space.names)`。XYZ 的顺序为世界 x、y、z，单位 m |
| `freeze(arm, names=None)` | 返回可复用的 `ConfigurationSpace`。默认选择末端链上的前两个主动转轴，顺序见 `space.names`。可传两个实际关节名。冻结后可反复查询点、线或网格，即使原会话继续运动或关闭，快照仍保留冻结时的场景 |

在同一线程上读写一个活动会话。需要后台几何计算时，先在该线程取得冻结快照，再交给工作线程。几何采样描述所选构型的占用状态。读实际惯性、伺服与负载响应可用 `advance_steps` 后的反馈，也可使用动力学试走。[冻结构型的字段与单位](构型空间无界面内核.md) · [动力学试走](动力学试走.md)

退出 `with` 会关闭现场并释放模型与动力学数据，即使你的变量仍指向这个会话。需要留存结果时，在退出前调用 `snapshot` 或 `freeze`。冻结快照持有独立的几何模型，结束查询后可释放相应变量。

### 已经开着三维窗口时

同一 Python 进程里已有 Qt 窗口或 OpenGL 上下文时，直接调用 `open_project(path)`。桌面会话继续负责视口和相机；新会话可以读取相机配置、编码器与关节反馈，采图和录像会提示当前会话禁用了渲染。上面示例中的 `MUJOCO_GL` 环境设置仅用于独立计算进程。

长批次可由工作线程在自己的 `with open_project(path)` 内创建、推进并关闭会话，把结果字典交回窗口。桌面会话的摄像与操作保留在 GUI 主线程。多个线程可以共享同一份 `freeze(arm)` 快照，各自查询不同的构型区间。持续运行的线程池可重用工作数据，释放快照或结束相应线程时会回收这部分数据。原生 Windows 视口与批量会话共存验收

在本机 AMD Radeon 图形环境中，后台运行 12,000 个物理步时，前台仍能转动视口并读取 640 × 480 的固定相机。运行 `.\runtime\python.exe -B -X utf8 checks/headless_desktop.py` 可在隔离的 Windows 桌面复验两种关闭顺序及后台查询的内存回收。

### 并发计算两个工程

在 ArmStudio 目录执行下面的例程。Windows 通过 `spawn` 启动两个进程，各自打开工程、查询 31 个构型，再让首轴向一侧移动少量角度。终端会打印每个工程实际完成的步数、两轴反馈和端面位置。运行时按 Ctrl+C 结束长批次。

```powershell
.\runtime\python.exe -B -X utf8 .\tools\headless_batch.py examples\V2_J1_J2 examples\bench --steps 2500 --jobs 2
```

编写自己的实验时，将工程路径发给子进程，在各自的 `with open_project(path)` 中设置目标。Windows 的进程池启动代码放在 `if __name__ == "__main__":` 下。进程之间可以传送取消事件与结果字典。两轴名称用列表或元组给定顺序，例如 `("J1", "J2")`。示例在检查到几何受阻时保留起始姿态，并在 JSON 的 `status` 中报告原因。一个工程打开失败时，其他工程已完成的结果仍会输出，退出码为 1。用户中止时报告每个任务已完成的步数，退出码为 130。[可运行批量例程](../tools/headless_batch.py)

### 工程内的 F5 脚本

F5 和 `--script --record` 注入的 `arm` 通过进程通信访问正在运行的现场。需要兼容这两个入口的脚本，用 `arm.joints()`、`arm.pose()`、`arm.wait(seconds)` 或 `arm.configuration_segment(...)`。普通 `--script` 与现场在同一进程，上述写法也适用。外部 `headless` 批量接口需要由当前进程持有的本地会话。运行 `.\runtime\python.exe -B -X utf8 checks/headless_batch.py` 可复验两个并发工程、取消后的精确续行、部分任务失败及 Windows 终端中止。并发与两种脚本运行模式的核对

本机一次并发验收中，V2 在第 203 步收到取消，台架独立完成 2,500 步。两个工程各续走 17 步，反馈与独立按相同步数重算完全一致。跨进程信号的抵达时间随调度变化，需要复现实验时请保存 `advance_batch` 返回的实际步数。

在便携目录运行 `.\runtime\python.exe -B -X utf8 checks/headless_api.py` 可复核。V2 的 80 个 2 ms 物理步与普通会话逐步执行的反馈完全相同，17 个冻结构型的末端世界坐标与 CLI 输出逐项相同。例程复制到独立中文目录后也能用便携解释器启动。专项验收数据
