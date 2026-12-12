# ArmStudio 机械臂仿真工作台

ArmStudio 是一个在 Windows 上运行的机械臂实验环境。你可以拖动关节、编写 Python 程序、录制手柄动作、查看相机图像，也可以用 MuJoCo 在后台计算关节反馈和末端位置。桌面界面使用 PySide6。

![V2 双轴机械臂仿真](assets/examples/v2-j1-j2.jpg)

## 从源码启动

1. 安装 64 位 CPython 3.12，并将仓库下载到本地。
2. 在仓库根目录运行 `setup.cmd`。首次安装需要联网下载 [锁定版本的依赖](requirements-win.lock)。
3. 双击 [start.cmd](start.cmd) 打开教学双轴臂，或双击 [打开 V2 双轴机械臂](tools/打开V2双轴机械臂.cmd)。在 V2 工程中，进入 Python 编辑器，打开 `01_two_axes.py` 并按 **F5**，观察肩、肘角度及末端坐标。

在项目目录的 PowerShell 中执行以下命令，可以独立推进 100 个物理步并打印仿真反馈。

```powershell
.\.venv\Scripts\python.exe tools\headless_example.py --steps 100
```

教学程序位于 [examples](examples)，桌面界面和仿真接口位于 [studio](studio)。示例包含推块、关节示教、构型空间和仿真视觉实验。V2 的两个关节分别为肩和肘，示例保持零端面附加质量。[V2 模型说明](examples/V2_J1_J2/README.md)

## 公开模型与实验数据

V2 和 Arm500 R2 的两根铝型材使用独立绘制的 20 × 20 mm 方管外形，保留 200 mm 长度、安装位置和名义中心孔。V1 B125 使用模型自带的碰撞体绘制外形。公开模型沿用本地模型的关节、碰撞体、显式质量与惯量。型材槽口、螺孔和 V1 详细外观有差异，涉及表面测距、视觉识别或 CAD 核对时应考虑这些差异。

示例内的教学台架、方块与 RGB-D 回放可离线运行。个人相机照片、原始桌面采集和本机验收日志保存在开发环境。视觉窗口可打开你自己的图像。运行实验后，可以为当前公开模型保存新的检查点。
