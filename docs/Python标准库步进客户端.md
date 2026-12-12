# 让自己的 Python 程序逐步控制仿真

在工作台中打开双轴工程，选 **帮助 → 当前工程的无渲染命令… → 从自己的 Python 程序调用**。保留默认的 5 步，点 **复制 Python 代码**，粘贴到自己的 `.py` 文件，用常用的 Python 运行。控制台会显示起始与结束的仿真秒、两轴反馈角和端面的世界坐标。代码中已填好本机安装和工程路径，移动安装目录或工程后可以重新复制。

选择 100 步可看更长一段反馈。点 **选取动力学现场…** 可让这次独立仿真从已有的 `.armstate` 开始；点 **改用工程初始姿态** 可移除此选择。**试算当前构型是否受阻** 使用最后一拍的实际关节角和冻结场景，受阻条件沿用构型空间的静态接触与从动限位判定。窗口示例沿用起态中已有的控制目标，只输出读数，工程、现场文件和正在运行的桌面仿真都保持原样。桌面复制及独立调用者验收

把安装包里的 `studio/step_client.py` 复制到自己程序旁边，即可 `from step_client import StepClient`。调用程序只用 Python 标准库，本次以 CPython 3.12 验证。ArmStudio 的 Python 解释器在独立进程内运行物理模型，两边的 Python 环境可以不同。在 ArmStudio 源码目录也可直接 `from studio.step_client import StepClient`。[客户端源码](../studio/step_client.py)

下面的程序取一次实际反馈，设定肩轴目标并走 100 步，然后试算另一个候选姿态。将 `package` 改为自己的完整安装或计算包的根目录。最后的 `.armstate` 要用新文件名。

~~~python
from pathlib import Path
from step_client import StepClient

package = Path(r"D:\工具\ArmStudioCompute")
project = package / "examples" / "V2_J1_J2"
output = Path("第一回合.armstate")

with StepClient(project, runtime=package, checkpoint_out=output) as arm:
    print("开始角度", arm.observe()["q_rad"])
    state = arm.step(100, {"J1": 0.70})
    print("仿真秒", state["time_s"], "实际角度", state["q_rad"])
    point = arm.probe({"J1": 0.67, "J2": 1.48}, differential=True)
    print("候选端面坐标（米）", point["tip_world_m"])

with StepClient(project, runtime=package, from_checkpoint=output) as arm:
    print("恢复时刻", arm.observe()["time_s"])
~~~

Windows 根目录使用包内 `runtime/python.exe`，也可将此解释器文件直接传给 `runtime`。使用源码环境时，通过 `runtime=解释器路径, app_dir=ArmStudio源码目录` 指定两者。Linux 计算包根目录使用随包的 `sh compute.sh stdio`，按包的要求准备系统 CPython 和随包库。客户端的相对工程、解释器、输入现场、输出现场都从**调用程序的当前目录**解析。普通 Python 文件可以在其他目录运行。

| 调用 | 使用方法 |
| --- | --- |
| `describe()` | 查看两轴名、限位和步长。可用于模型原名与 J1/J2 不同的工程 |
| `observe()` | 同一步读取目标、反馈、速度、末端和实际接触 |
| `step(count, target_rad=None)` | 可先设一个或两个具名角目标（rad），再走整数个物理步，返回步进后的反馈 |
| `probe(q_rad=None, differential=False)` | 试算同一场景中的候选点。省略角度取实际反馈，给角度时须同时指定两轴。微分切向单位为世界 mm/度 |
| `reset()` | 回到工程初始状态，连接内步号归零 |
| `close()` / `abort()` | 显式正常结束并确认现场，或主动放弃本次现场。推荐用 `with` 管理生命周期 |

同一个客户端可由多个线程调用，每次仅发送一个请求，按请求编号核对应答。线程的执行先后取决于取得请求槽位的次序。需要同步两个独立实验时，分别创建两个客户端。接口和底层 JSONL 使用相同的物理步、单位及几何判定。[底层协议与字段](无渲染本地进程接口.md)

### 错误、超时和现场文件

- `StepRequestError` 的 `code` 为 `invalid_request` 时，可以在同一个 `with` 块中捕获异常、更正目标，再步进。例如给 J1 超限角会退回该条请求，时钟与目标保持原值。
- `timeout` 默认为 15 秒，可在构造时按模型的单批步进耗时设定。若异常提示“尚未发送”，表示等待其他线程时已超时，会话仍可用。请求一旦交给管道，超时、断管、半条回复或应答编号不匹配都会中止该会话，不自动重发。此时上一条动作可能已经执行，须由调用程序决定从哪个已确认现场重新开始。
- 正常离开 `with` 或主动调用 `close()` 时，服务先将现场写入目的地旁的专属暂存目录，客户端核对带路径的关闭回执和退出码 0，才发布目标文件。原目标若已存在会保留。同名竞争时只有一方可以发布。`with` 内的未捕获异常或 `abort()` 会放弃尚未发布的结果。
- 若调用程序被操作系统直接终止，检查最终文件名。发布前就退出时，该文件不会出现。如果正好在关闭确认阶段中断，目的地旁可能留下 `.armstudio-step-…/pending.armstate`。它是未发布的暂存件。确认相关进程均已退出后可以删除该暂存目录。已经完成原子发布的文件可以正常恢复。

Windows 验收在无 NumPy、MuJoCo、Qt 的隔离调用者中执行，六个线程交错完成 12 条指令，共 78 步。实际仿真时钟为 0.156 秒，重开现场后的反馈逐项一致。检查还覆盖超时、排队、错号、截断回执、同名文件竞争和调用程序直接退出。独立客户端验收

桌面入口可从源码目录复查。运行 `.\.venv\Scripts\python.exe -B -X utf8 checks/headless_command_window.py --private`。要复查已包含新版窗口的完整安装，在命令后加 `--app "安装根目录"`。测试在 Windows 私有桌面点复制，使用进程内的剪贴板替身，再由普通 Python 的 `-I -S` 隔离模式运行所收到的代码。便携预览复核
