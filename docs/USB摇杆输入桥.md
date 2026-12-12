# 本机 USB 摇杆输入桥

GLFW 在独立进程中读取本机操作系统识别的摇杆和手柄。桥程序将采样写入已有的 `armstudio.gamepad/v1` 专用快照文件，ArmStudio 的手柄控制窗口及二维沙盒均可作为读取方。一个文件应由一个采集程序发布。设备 GUID 通常表示同一型号的映射，当前连接另外获得临时 token；拔出重接需要重新选择。[GLFW 输入接口](https://www.glfw.org/docs/latest/input_guide.html#joystick) · [两个沙盒与 V1 分支的接口证据](手臂控制接口核对.md)

## 在命令行查看与发布

在 ArmStudio 目录运行。第一行列出设备及本次连接标识；后两行的槽位 0 为示例，按本机实际枚举改写。

```powershell
.\.venv\Scripts\python.exe -m studio.joystick_bridge --list
.\.venv\Scripts\python.exe -m studio.joystick_bridge --id 0 --seconds 10
.\.venv\Scripts\python.exe -m studio.joystick_bridge --id 0 --output "$env:TEMP\armstudio-pad.json"
```

标准 gamepad 使用 GLFW 已匹配的设备映射：左、右摇杆的 X 向右为正，Y 转换为向上为正；扳机组合值为 RT−LT（右扳机独压为 +1），使能按钮是左肩键 LB。启动时如已按住使能，须先松开再按下。软件不会向手柄发送振动或向实物机械臂发送指令。

普通摇杆需先查看 `raw_axes` 与 `raw_buttons`，逐个拨动轴和按键以确认编号。保存下列形式的映射 JSON，运行发布命令时加 `--mapping <路径>`。索引从 0 起，示例编号应换成实际观察值；原始轴按 `invert` 决定方向，缺省协议轴为零。原始映射中的 `RT-LT` 可显式绑定一个有符号合成轴。

```json
{
  "enable_button": 1,
  "axes": {
    "LX": {"index": 0, "invert": false},
    "LY": {"index": 1, "invert": true}
  }
}
```

在 ArmStudio 的手柄窗口选择外部快照；二维沙盒可用 `--three --gamepad-json <同一文件路径>`。两个沙盒各自按已有的使能和回中流程取得控制。桥按约 50 Hz 重新读取设备，停止时发布一次全零、使能关闭的快照。拔出设备或已绑定通道消失会结束发布，重新出现的同型号设备需手工选中。采集进程被强制杀死时，读取方按其已有 250 ms 心跳规则拒绝陈旧数据。

## 设备助手进程接口

`python -u -m studio.joystick_bridge --worker` 从 stdin 读 UTF-8 JSONL，向 stdout 写 UTF-8 JSONL。启动及热插拔会输出 `devices`。命令 `list` 可立即刷新，`monitor` 指定 `id` 与本次枚举的 `token`。监看样本含原始轴、按钮及可用的标准通道。命令 `start` 传 `mode`（`standard` 或 `raw`）、专用文件 `path`，原始模式另传上述 `mapping`。正常停止后继续只读监看。命令 `quit` 或 stdin EOF 会释放发布并退出。配置和读取失败由 `error` 返回；源码及独立可执行检查如下。[设备桥](../studio/joystick_bridge.py) · [检查脚本](../checks/joystick_bridge.py)

## 已验证的范围

本机已用 GLFW Python 2.11.1 和原生 GLFW 3.4.0 Win32 初始化并实际枚举，运行时设备数为 **0**。软件注入检查覆盖标准肩键、双摇杆、扳机差值、原始轴反向、缺少使能或绑定轴、拔出重选及旧快照过期。还在真实子进程里驱动相同协议，回读磁盘快照，并核对正常停止与 stdin EOF 的末帧。这些证据验证了软件路径。具体实体摇杆的轴序、按键布局和操作系统枚举结果仍需接入该设备后确认；V1 分支的原始报文仍待其发送端或接收端源码核实。验收数据
