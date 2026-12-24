# Python 控制接口

## 传动与控制实验 drivelab

在源码目录使用工作台 Python 运行。也可将本地只计算会话传给 inspect 和 compare。compare 为各模式建立独立副本。

~~~python
from studio import drivelab

project = "examples/V2_J1_J2"
cfg = drivelab.defaults(drivelab.inspect(project)[0])
cfg.update(profile="reverse", backlash=0.004)
result = drivelab.compare(project, cfg)
for name, run in result["modes"].items():
    print(name, run["metrics"]["rmse"])
print(drivelab.save("drive-reports", result))
~~~

[模型定义](传动模型与单位.md) · [操作与批量扫描](传动实验工作区.md) · [输入整形](输入整形与系统辨识.md)

## 批量实验 experiment 与 case

在源码根目录使用项目 Python 运行。普通 F5 不会自动调用批量钩子。编辑器支持 `experiment.` 与 `case.` 补全和 F1 检索。

~~~python
from studio import experiments as experiment

folder = experiment.run(script="examples/experiments/minimal.py",
                        count=1000, seed=12345, workers=4)
print(experiment.summary(folder)["success_rate"])
print(experiment.export(folder))
~~~

使用 `generate(case)` 返回实际输入，`setup(arm, case)` 初始化，`run(arm, case)` 运行算法，`evaluate(arm, case)` 返回含布尔值 success 的字典。纯算法的 arm 为 None，物理实验传入独立仿真会话。只有 run 必需。请只运行可信脚本。

[完整教程与复现示例](批量实验入门.md) · [后台任务与中断恢复](实验进程与恢复.md) · [指标口径](实验统计与示例.md)

## 设备对象 robot

`arm` 始终控制仿真，`arm.robot()` 仍查询模型。`robot` 单独访问工程设备服务。普通 F5、普通命令行脚本均不授予实机运动权限。编辑器输入 `robot.` 可补全，按 F1 搜索完整方法名。设备参数均为度、毫米、毫秒或脉冲，区别于仿真接口的弧度、米和秒。

```python
print(robot.status())          # state、script_allowed、connection_id、telemetry
print(robot.capabilities())    # 设备信息、关节名、actions
print(robot.presets())         # 参数的候选值，不保证任意组合均合法
print(robot.joints())          # commanded_deg、measured_deg、pulses，未知为 None
print(robot.motion_profile())  # 当前设备离线参数的副本
```

从源码目录运行 `.\.venv\Scripts\python.exe -B -X utf8 tools/robot_mock.py` 即可在无界面模拟设备上完成一轮直线往返。[完整示例](../tools/robot_mock.py) 也可复制到自己的工程。用编辑器时，先在 [设备管理](设备工作区.md) 连接 MockRobot 并允许当前工程控制，保存脚本，点 **授权并运行编辑器入口一次**，确认实际入口。固定入口规则与多标签保存规则同 F5。以下示例只运行于模拟设备。

```python
from time import sleep

status = robot.status()
if status["is_mock"] and status["script_allowed"]:
    robot.hold(confirmed=True)
    sleep(1.1)  # 主机时间。arm.wait() 只涉及仿真
    robot.test_line(angle=90, distance=35, confirmed=True)
    print(robot.wait()["pulses"])
    robot.release()
```

运动请求通过校验后异步提交，调用 `robot.wait()` 获取本次完成回执。未取回结果前不能再提交运动。保持、释放和中止会等待各自的回执。`robot.stop()` 请求停止释放并撤销授权，无法代替硬件急停。运行中的释放也会中止动作。若脚本先结束，服务将请求中止。禁止在 F5 子进程另开物理串口。只运行可信本地 Python，工程授权约束的是平台 API，不提供操作系统沙箱。

| 预设 | 参数与单位 |
| --- | --- |
| `test_joint(axis, direction, count, period_ms, curve, both=..., confirmed=True)` | 轴号、A/B、脉冲、峰值间隔 ms、曲线、是否双轴保持 |
| `test_leg(direction, period_ms, curve, confirmed=True)` | 肩轴单程 A 或 B，峰值间隔 ms |
| `test_elbow(count, period_ms, curve, confirmed=True)` | 肘轴往返，单程脉冲数、峰值间隔 ms |
| `test_line(angle, distance, confirmed=True)` | 固定起姿，0～359 整数度，10 或 35 mm |
| `test_sweep(degrees, confirmed=True)` | 肩轴长程往返，15 或 90 度 |
| `test_circle(radius, curve, mounted=..., confirmed=True)` | 半径 mm，是否装配执行器。100 mm 档另需 `large_confirmed=True` |

曲线 ID 为 `flat`、`ramp`、`quintic`。参阅 [固件有效组合和起姿限制](XH09.md)。脚本中的确认值不能替代真板的每次人工确认。工程脚本若权限不足、参数不合法、前置条件不满足、通信异常或动作被中止会收到异常。没有自动重试和近似替代。暂不支持任意目标或轨迹下发。

## 仿真对象 arm

用 `arm.plan_pose(xyz, quat)` 可分别检查工具的世界位置和世界朝向。教学台示例演示在相同位置依次把探头转到 +40° 与 −40°。[位姿逆解、路径预检与误差](完整位姿逆解.md)

工程脚本可用 `snap = arm.frames()` 在同一物理步读取连杆、末端、相机和方块的位姿，再用 `snap.transform_point()` 或 `snap.transform_direction()` 双向换算。[坐标名称、相机轴与 RGB-D 算例](工程坐标系.md)

在编辑器输入 `arm.` 会列出可调用的方法。按 **Ctrl+空格** 可在光标处重新打开补全。输入 `arm.reset({"` 或 `arm.set_target("` 会列出本工程有驱动的关节和各自的 rad/m 范围。查询 `arm.joints()[` 的带引号键时还可以选择从动关节。相机名和传感器名也从当前模型读取。补全可以撤销。

按 **F1** 打开可搜索的 API 参考，查看真实签名、单位和按当前工程生成的示例。点“插入到当前行下方”，再按 F5 可以运行。R2 实测从这里插入 J1 点动和 `capture` 代码，得到 480×640×3 的真实仿真相机数组。编辑器画面 · 运行结果

在 V2 双轴裸臂工程按 **F1** 搜索“传动”，插入示例后按 F5，可以读取本次仿真的端点负载和肩轴齿隙。输入 `arm.transmission()["J1"]["` 会提示齿隙、转速、加速度和力矩上限的字段与单位。单独调用 `arm.transmission()` 只读，传入设置字典会复位仿真。示例中的设置行默认已注释。还可分别搜索 `arm.mark(` 和 `arm.measure(` 插入事件与末端高度测量，在运行分析中核对。传动接口画面 · [参数与单位说明](V2传动与载荷.md)

从 **工具 → Python 编辑器** 新建或打开 `.py`，按 **F5** 保存并运行，**Shift+F5** 中止。脚本可以直接使用 `arm` 对象。桌面脚本在独立 Python 进程执行，命令经过桌面控制器进入当前场景。脚本支持标准 `if __name__ == "__main__"` 入口、同目录模块和工程根目录的相对数据路径。无界面模式沿用相同的入口和工作目录：

```powershell
.\.venv\Scripts\python.exe main.py examples/bench/project.json --script scripts/03_push.py
```

在自己的 Python 程序里可直接管理会话：

```python
from studio.control import Session

with Session.load("examples/bench/project.json") as arm:
    print(arm.robot()["links"], arm.joints())
    arm.trajectory([(0.8, {"elbow": -0.25}), (1.6, {"shoulder": -0.2})])
    print(arm.pose(), arm.contacts())
```

## 从指定角度开始实验

在 V1 B125 或 V2 双轴裸臂工程中，把这段放在脚本开头。按 **F5** 后，机械臂在仿真第 0 秒直接处于 J1 = 30°、J2 = 60°，无需调用 `wait()`。

```python
from math import degrees, radians

arm.reset({"J1": radians(30), "J2": radians(60)})
joints = arm.joints()
for name in ("J1", "J2"):
    print(name, round(degrees(joints[name]["value"]), 2), "°")
```

重置时关节速度清零，主动关节的目标与起始位置一致，场景物体也恢复初态。只写 `arm.reset({"J1": radians(30)})` 时，J2 回到工程默认角度。指定的姿态仅在本次重置生效，之后调用 `arm.reset()`、`arm.reset({})` 或点击工具栏的 **重置** 都会恢复原工程初态。

`positions` 字典只接受独立驱动的关节名。转动轴用弧度，滑动轴用米。关节名无效、指定从动轴、数值非有限或超出限位时，调用会报错并保留当前仿真状态。

## 指定方块初态

在台架推块工程中，输入 `arm.reset(blocks={"` 可补全方块名。每个方块用三个数表示，依次是世界 X、Y（毫米）和绕世界 Z 轴的绝对角度（度，俯视逆时针为正）。只支持初始水平放置的自由方块，保留工程初始高度。

```python
layout = {"cube": (165, 80, 30)}
arm.reset(blocks=layout)
print(arm.frames().pose("object:cube")["pos"])  # 读回位置的单位是米
```

可以在同一次调用中写入多个方块，也可以同时指定关节，例如 `arm.reset({"J1": 0}, blocks=layout)`。请用当前工程的实际名称。未指定的方块和关节回到工程初态。名称或数值无效时整次复位取消。脚本需先检查位置是否越界、相交及可达。重新运行同一份布局可以复现实验，调用 `arm.reset()` 或点 **重置** 恢复原工程布局。

## 用 Python 设置末端死区

在水平双轴仿真工程中，按 **F1** 搜索 `set_dead_zone`。长度用毫米，关节角用度。下面用肩轴周围的圆预留 120 mm 的末端距离，同时收窄两轴的规划范围。

```python
from math import radians

arm.reset({"J1": radians(0), "J2": radians(90)})
arm.draw_rect("工作区", (0, 150), (400, 300))
zone = arm.set_dead_zone(radius=120, j1=(-45, 110), j2=(30, 160))
print(zone)
```

按 **F5** 运行结束后，点 **拖动末端 → 全域**。虚线按有效角度范围绘制，橙红圆标出末端禁入区。拖动时检查起始姿态、目标和中途路径。受阻时查看提示，无法直接提交该预览。如果起姿已经落入死区，先清除死区或用 `arm.reset(...)` 选择合法起姿。

| 参数 | 用途 |
|---|---|
| `radius` | 非负半径，圆周允许到达，0 表示关闭圆形限制。 |
| `center` | 默认跟随肩轴。指定 `center=(80, 150)` 时，圆心固定在世界 XY 平面上的该位置。 |
| `j1`、`j2` | 从基座到末端的前两根主动转轴的允许范围。未指定时使用模型原有限位。超出模型的部分会裁掉，无有效交集时报错并保留旧设置。 |
| `j3` | 可选的第三主动转轴，转动时末端参考点须保持不动。可设不对称范围。没有该轴的工程省略此项。 |

每次设置都替换上一组参数。返回字典包含 `radius`、`center`、`j1`、`j2`、`j3` 和被裁剪的关节名列表 `clipped`。例如 V2 模板的 J2 最大为 160°，传入 `j2=(30, 180)` 会得到 30°～160°。没有腕轴时 `j3` 为 `None`。未设置死区或已清除时，`arm.get_dead_zone()` 返回 `None`。

带同心腕轴的工程可一次设置三个角度范围。J3 表示腕轴自身相对小臂的关节角。双轴图中若未选择 J3 作坐标轴，试算使用冻结时的腕角。

```python
arm.set_dead_zone(radius=0, j1=(-20, 100), j2=(30, 150), j3=(-60, 75))
zone = arm.get_dead_zone()
print("腕轴有效范围", zone["j3"], "裁剪轴", zone["clipped"])
```

```python
arm.set_dead_zone(135)                      # 仅保留肩轴周围的圆
arm.set_dead_zone(40, center=(80, 150))     # 改为固定在桌面坐标的圆
arm.set_dead_zone(j1=(-40, 100))            # 仅限制第一轴
arm.clear_dead_zone()                       # 恢复模型范围
```

死区随本次会话保留，复位、同步方块和清除矩形不会清除它。可从 **场景 → 清除自定义死区** 移除。重新打开工程后需重跑设置脚本。

双轴构型采样保留完整模型坐标范围，命中死区的采样点标为 `blocked=True`，`contacts` 中对应的 `kind` 为 `"dead_zone"`。更改死区后请重新冻结和试算。可用 `arm.preview_trajectory` 在副本里检查实际步进。直接下达 `set_target`、`trajectory` 或复位命令仍按模型执行。自定义圆只约束末端参考点，不会添加物理碰撞体，也无法保证腕部、夹爪或连杆有足够净空。

## 在桌面画矩形

在 Python 编辑器按 **F1** 搜索 `draw_rect`，可以插入一对虚线试夹框。下面的 V2 示例用默认的实线白框标出工作区，再画出红、绿、蓝三个放置区。坐标和尺寸都可以按实验调整，运行脚本不会更改工程的默认布置。

```python
arm.draw_rect("工作区", center=(0, 150), size=(400, 300))
arm.draw_rect("红区", (-125, 240), (100, 80), "red", fill=0.2)
arm.draw_rect("绿区", (0, 240), (100, 80), "green", fill=0.2)
arm.draw_rect("蓝区", (125, 240), (100, 80), "blue", fill=0.2)
```

**画矩形时，长度用毫米，角度用度。** 从 `arm.pose()["pos"]` 或 `arm.state()["objects"]` 读出的世界坐标以米为单位。要在桌面上标出当前末端的投影，可以先换算 X、Y。

```python
x, y, _ = arm.pose()["pos"]
arm.draw_rect("末端投影", (x * 1000, y * 1000), (30, 30), "cyan")
```

| 参数 | 含义 |
|---|---|
| `name` | 用非空字符串命名。再次使用同一名称可以移动或重画该矩形。 |
| `center`、`size` | 世界 XY 坐标中的中心 `(x, y)` 和旋转前沿 X、Y 的完整边长，单位 mm。两条边长都应大于 0。 |
| `color` | 默认为 `"white"`。还可用 `"red"`、`"green"`、`"blue"`、`"yellow"`、`"cyan"`、`"orange"`、`"magenta"`、`"purple"`，或每个分量在 0 到 1 之间的 RGB 三元组，如 `(1, 0.5, 0)`。 |
| `angle`、`z` | 绕矩形中心旋转的角度和世界 Z 高度（mm），均默认为 0。从 +Z 俯视，逆时针为正。 |
| `fill`、`width` | 填充不透明度从 0 到 1，默认值 0 只画边框。边框沿矩形内侧绘制，线宽须大于 0，默认 2 mm。 |
| `dashed` | 默认 `False` 画实线。传 `True` 自动分段绘制三维视图中的虚线边框，填充仍由 `fill` 控制。 |
| `zone` | 默认 `True`，允许 [`arm.draw_cspace`](#自定义构型空间与三维预览) 按整个矩形计算区域格点。传 `False` 时只在三维视图标注，构型图和返回的区域字典都跳过该框。 |

### 用虚线标出试夹位置

假设一个边长 50 mm 的方块中心位于 (0, 150) mm，两指沿 X 方向开合。给每根手指画一个 27 × 11 mm 的矩形，中心距方块中心 25 + 13.5 = 38.5 mm。两框之间刚好留出 50 mm。下面的示例只演示标注，实际使用时对通过筛选的方案画框即可。

```python
arm.clear_rects(prefix="示例试夹/")
for side, x in (("左", -38.5), ("右", 38.5)):
    arm.draw_rect("示例试夹/" + side, (x, 150), (27, 11), "purple",
                  z=52, width=1.5, fill=0.12, dashed=True, zone=False)
```

若方块底面在 Z = 0 且高 50 mm，`z=52` 让俯视时的框线高出方块 2 mm。矩形显示在主视图和布局中的副视图，不参与物理计算或点选，也不会出现在仿真相机图像里。改用虚线不会改变区域的格点数。

脚本结束、仿真重置、同步或撤销视觉方块后，矩形都会保留。每次重画前先用 `arm.clear_rects(prefix="示例试夹/")` 清除同前缀的旧框，工作区和三色放置区会保留。前缀须为非空字符串，不能同时传入完整名称 `name`。用 `arm.clear_rects("红区")` 单独清除红区。调用 `arm.clear_rects()`、选择 **场景 → 清除脚本画框**、重新打开或切换工程都会清空全部矩形。

## 自定义构型空间与三维预览

在双轴工程里，打开 **场景 → 双轴构型空间**。在 Python 编辑器按 **F1** 搜索 `draw_cspace` 并插入示例，或把下面的代码粘贴到 V2 双轴裸臂的空白脚本，按 **F5**。用 **图层** 切换显示，悬停查看格点信息，点击格点在三维视图预览对应姿态。预览不会向关节发送运动指令。

**对照三维俯视图。** 勾选 **左右翻转** 让横轴 J1 向左增大，勾选 **上下翻转** 让纵轴 J2 向下增大。两项可以组合，窗口较窄时在 **图层** 菜单内切换。刻度和所有叠加图层一起翻转，方向键按画面方向移动。翻转后仍用原来的 `grid[i][j]` 和角度，脚本无需改动。两轴仍表示关节角，区域的形状和距离与世界 XY 平面可能不同。

### 用仿真采样生成一个小网格

下面的示例用 `configuration_segment` 读取 25 个姿态的末端坐标，在中心格点标记一个示例方块 R1。整个过程不会移动机械臂，也不会在场景中创建实体。

```python
from math import radians
from types import SimpleNamespace

grid = []
for i in range(5):
    a = radians(10 + i * 5)
    line = arm.configuration_segment((a, radians(80)), (a, radians(100)), samples=5)
    row = []
    for j, sample in enumerate(line["samples"]):
        x, y, _ = sample["xyz"]  # 世界坐标，单位为米
        row.append(SimpleNamespace(i=i, j=j, x=x*1000, y=y*1000, ids=[]))
    grid.append(row)

center = grid[2][2]  # J1 = 20°，J2 = 90°
center.ids.append("R1")
arm.draw_rect("目标区", (center.x, center.y), (120, 80), "cyan", angle=15, fill=0.2)
zones = arm.draw_cspace("示例网格", grid, origin=(10, 80), step=5, zone_fill=0.35)
print("目标区内的格点数", len(zones["目标区"]))
arm.draw_cspace_points("搜索点", [grid[1][2], grid[2][3]], color="orange")
arm.draw_cspace_path("示例路径", [(10, 80), (20, 90), (30, 85)], color="green")
```

在 **图层** 菜单里查看每个区域命中的格点数，勾选或取消勾选可单独显示或隐藏这个区域。点击中心格点，核对 `grid[2][2]`、R1 和两轴角度。选择 **图层 → 预览路径 · 示例路径**，再点 **播放** 或拖动进度条，三维视图会沿这条折线预览姿态。

**调节区域填充。** 例子中的三维目标区填充不透明度为 20%，构型图中为 35%。打开 **图层 → 区域填充**，选 **仅轮廓** 或某个不透明度可临时覆盖脚本的显示效果，选 **跟随脚本** 恢复。填充不影响区域内的格点数。

### 接入已有的网格

如果已有 `cspace.py`，可以保留原来的建图和方块更新逻辑。先在同一会话中用 `arm.draw_rect` 画出目标区域，再在网格更新之后调用 `arm.draw_cspace`。示例中的常量和函数由自己的模块提供。

```python
from cspace import build_space, refresh_blocks, J1_MIN, J2_MIN, STEP

grid = build_space()
blocks = refresh_blocks(grid, arm)
zones = arm.draw_cspace("方块分布", grid, origin=(J1_MIN, J2_MIN), step=STEP, blocks=blocks)
for name, cells in zones.items():
    print(name, len(cells))
```

| 输入 | 约定 |
|---|---|
| `grid[i][j]` | 非空的矩形网格，单个图层最多 1,000,000 个格点。第一个下标沿横轴 J1 增长，第二个沿纵轴 J2 增长。每格的 `x`、`y` 是末端在世界坐标系中的毫米值。 |
| `cell.ids` | 可选的方块编号列表。单个编号以 R、G、B 开头时分别显示红、绿、蓝，多个编号如 `["R1", "G2"]` 显示紫色。 |
| `origin`、`step` | `origin` 是 `grid[0][0]` 的两轴角度。步长可传正数或两轴各自的正步长。例如 `origin=(10, 80), step=(5, 2)` 时，`grid[2][3]` 对应 (20°, 86°)。图层接口统一用度。 |
| `blocks` | 可选的方块字典，按编号读取对象的 `angle` 属性（度），供查看格点信息时使用。 |
| `zones` | 默认映射当前会话中 `zone=True` 的矩形，包括旋转矩形和虚线框。传 `zones=False` 时该图层仍显示网格和方块投影，跳过所有区域映射，返回空字典 `{}`。 |
| `zone_fill` | 默认为 `None`，各区域沿用对应 `arm.draw_rect` 的 `fill`。传 0 到 1 的数可统一设置该构型图层内的区域填充不透明度。0 只画轮廓，1 完全不透明。三维矩形的填充保持不变。 |

**每个矩形单独取交集。** 返回字典的键为矩形名，值为落在该矩形内、符合模型角度限位和当前自定义死区约束的原始格点对象列表。无需给格点增加区域字段。若两个区域重叠，同一格点可同时出现在两份列表中。区域只有一部分可达时只收录相交的格点。完全没有命中时保留区域名并返回空列表。采样较稀也可能漏掉窄区域，空列表只说明当前网格中没有匹配点。

**更新区域和方块。** 改动三维矩形或自定义死区后，图中的区域自动按现有网格重新计算。脚本已经拿到的 `zones` 字典中，各列表仍保留当时的成员。要读取最新列表，请再次调用 `draw_cspace`。方块移动后，先更新网格中的方块编号和 `blocks`，再用同名图层重画。

**对照三维预览。** 区域计算读取脚本提供的 `x`、`y`。三维预览根据关节角度和当前模型计算末端位置。若读数不同，请核对底座位置、臂长、单位和网格角度。原生 **碰撞图** 独立检查机械臂接触等约束。区域内有格点并不保证方块能完整放入或机械臂能沿某条路径无碰撞地到达。

**点和路径**可传两轴角度对（度），也可传带 `i`、`j` 的格点对象。格点默认沿用最近一次绘制网格时的 `origin` 和 `step`，也可以在调用时同时指定这两个参数。画路径只按给定顺序连线，至少两个点时可从 **图层** 菜单预览。用 `arm.clear_cspace("示例路径")` 清除指定图层，或用 `arm.clear_cspace()` 清除所有自定义构型图层。三维矩形可另用 `arm.clear_rects("目标区")` 清除。

## 方法速查

| 方法 | 参数和结果 |
|---|---|
| `robot()`、`joints()` | 连杆父子关系、关节与末端定义；按名称索引各关节的反馈、目标、类型和范围。从动轴目标为 None |
| `state()` | 仿真时间 time（秒）、反馈时刻 received_at、最近目标或轨迹提交时刻 command_timestamp（Unix 秒）、运行状态、错误、关节、对象位置、末端与接触。复位后命令时刻为空。为区分同一系统时钟刻度内的连续提交，命令时刻按最小浮点增量保持递增，反馈时刻不早于对应命令。轨迹各步沿用同一提交时刻。 |
| `pose()` | 世界坐标中的末端 pos（m）和 quat（w,x,y,z） |
| `set_dead_zone(radius=0, *, center=None, j1=None, j2=None, j3=None)` | 设置末端禁入圆、双轴及可选同心腕轴的允许角度范围，单位为毫米和度。[示例](#用-python-设置末端死区) |
| `get_dead_zone()` | 返回本次会话生效的死区字典，未设置或清除后返回 `None`。 |
| `clear_dead_zone()` | 清除本次会话的自定义死区，恢复原模型规划范围。 |
| `draw_rect(name, center, size, color="white", *, angle=0, z=0, fill=0.0, width=2.0, dashed=False, zone=True)` | 在三维视图添加或更新矩形，长度用 mm，旋转用度。[工作区示例](#在桌面画矩形) · [虚线试夹框](#用虚线标出试夹位置) |
| `clear_rects(name=None, *, prefix=None)` | 按完整名称清除单个矩形，或按非空前缀清除一组矩形。无参数时清除全部矩形。 |
| `draw_cspace(name, grid, *, origin, step, blocks=None, zones=True, zone_fill=None)` | 在双轴构型图上绘制网格和方块投影，返回各区域内的格点列表组成的字典，跳过 `zone=False` 的矩形。[示例和单位](#自定义构型空间与三维预览) |
| `draw_cspace_points(name, points, color="yellow", *, origin=None, step=None)` | 标出一组两轴角度对（度）或格点。 |
| `draw_cspace_path(name, path, color="green", *, origin=None, step=None)` | 按顺序连接两轴角度对（度）或格点，不执行运动。 |
| `clear_cspace(name=None)` | 清除一个或全部自定义构型图层。 |
| `set_target(name,value)` | 位置目标。旋转关节用 rad，移动关节用 m。执行器力或力矩受模型限制；设目标后调用 wait 或推进仿真才能观察反馈 |
| `wait(seconds)` | 从当前时刻继续推进指定仿真时长。在桌面等待期间仍可暂停、中止 |
| `trajectory(points)` | 接受一组 (相对起点的秒数, {关节名: 目标})。时间严格递增，全部路点先校验。各段由当前命令目标作三次平滑插值，各路点速度为零，未提交的关节保持目标。结束表示指令时间到达，机械反馈可能仍有误差 |
| `preview_trajectory(points, limits=None, *, max_samples=0, settle_s=.35)` | 复制当前仿真，按实际物理步试走同一组路点。返回碰撞、越限、速度、误差与可选采样。脚本可以依据 `result["ok"]` 决定是否另行调用 `trajectory`。[字段与示例](动力学试走.md#工程-python-先试走再执行) |
| `configuration_segment(start,end,samples=81)` | 在静态场景采样双轴构型直线。输入关节弧度，输出每个构型的末端世界位置（m）和接触。不推进仿真，不需要渲染。[无渲染 CLI 与 Python](双轴构型空间与无渲染运行.md) |
| `compare_paths(start,end,samples=81,*,names=None)` | 在调用时冻结双轴现场，返回关节直线路径和端面直线路径、接触及连续逆解失败的原因。关节用 rad，世界 XYZ 用 m。F5 和终端都可只读查询。[示例与返回字段](双轴路径反向对照.md) |
| `plan_position(xyz,duration,tolerance)` | 世界位置目标（m），返回 ok、reason、error_m、targets、points。可将成功结果的 points 交给 trajectory。局部求解考虑关节限位，不验证全局可达性、沿途避障或末端朝向 |
| `contacts()` | 此时刻接触点所属几何 (a,b)、有符号距离 distance（m），以及当前约束解的法向/切向力（N）、作用于 b 的世界力矢量、接触偶矩（N·m）和相对切速（m/s）。多点接触分别记录。[力的方向与字段说明](接触力与夹持检查.md) |
| `project_dir()` | 当前项目目录的绝对路径字符串，适合定位项目自己的标定、图像和结果文件 |
| `read_input(relative_path)` | 返回当前工程数据文件的原始 `bytes`。F5 和终端 `--record` 会将同一份字节归档，并记录路径和 SHA-256。可在运行分析中核验、导出，或从记录重建工程。[工程输入的版本与复现](显式归档工程输入.md) |
| `cameras()`、`sensors()` | 按名称返回相机配置、编码器最近采样。每条读数包含 `time`、`value` 和 `unit`，单圈绝对编码器另含 `raw_count` |
| `board_encoders(record=False)` | 读取当前工程在串口监视器显式共享的 MT6701 板帧。返回来源、板载毫秒、本机帧龄、逐轴原码和可用的标定关节角。F5 中传入 `record=True` 可按新帧或状态变化写入运行日志。[串口设置与字段](F5读取板载编码器.md) |
| `capture(name="overhead", depth=False)` | 返回该相机的 BGR 图、仿真时刻、内参 `K`、外参 `T_world_camera` 和同步状态。启用深度后 `depth` 为米制 float32 数组 |
| `capture_set(names=None, depth=False, frames=None)` | 一次冻结一个物理步。按名称从 `group["frames"]` 取各相机 BGR、Z 深度和内外参，关节与传感器反馈在顶层。可用 `frames=["site:tip"]` 附加同一步的坐标快照 `poses`。省略 `names` 采集全部已配置相机。[双相机实测与图像点对应](双相机同帧采集.md) |
| `show_image(title, bgr)` | 在桌面的 Python 图像窗口显示 `uint8` 三通道 BGR 图。无界面模式将最近一次图像写入 `runs/images/last-preview.png` |
| `start_recording(name="overhead", fps=15, depth=False)`、`stop_recording()` | 在仿真时钟上采集。开始返回录像目录，停止返回路径和帧数。桌面脚本完成、中止或重置时收尾；无界面会话关闭时也会收尾 |
| `reset(positions=None, *, blocks=None)` | 重置整个仿真，可指定[关节初态](#从指定角度开始实验)（rad 或 m）和[方块初态](#指定方块初态)（mm、度）。 |
| `start()/pause()/step()/stop()` | 启动、暂停、推进一个固定步、清除后续轨迹并停在当前帧。无界面程序手动 step/wait/trajectory 推进时钟 |

## 教学程序

| 文件 | 可观察的结果 |
|---|---|
| scripts/01_joints.py | 先给肘轴下命令，再同时驱动肩与肘，打印反馈 |
| scripts/02_trajectory.py | 两轴沿三个有时间的路点运动并回零 |
| scripts/03_push.py | 肩轴扫过方块侧面，物理解算接触，打印位移与结束时的接触对 |
| scripts/04_vision_feedback.py | OpenCV 从顶视相机的彩色和深度数据估计方块中心，测得位移达到 30 mm 后停止 |

R2 项目按它自身的关节名称设置夹爪驱动，名称和单位可用 joints() 查询。联动从动轴反馈可读，独立命令发给主驱动。

相机参数、坐标系及各数据字段见[相机与编码器](相机与编码器.md)。既有 Pocket3 程序的迁移、可运行代码与录像结构见[视觉开发](视觉开发.md)。

## 运行记录与中止

桌面执行脚本时，项目 runs/ 下产生 UTF-8 JSON Lines 文件。记录包含开始、按约 50 ms 仿真时间采样的反馈与接触、脚本输出、结束原因或含行号的异常栈。采样频率受界面刷新影响。执行本机信任的 Python 文件，子进程拥有当前用户的文件访问权限。停止按钮能中止正在进行纯 Python 计算的脚本。通过 API 发送的关节命令只作用于当前仿真会话。

## 后端接入

`studio.simulation.Backend` 约定步进、复位、命名目标、反馈和关闭。控制器支持通过 backend_factory 注入后端。未来的硬件适配器须区分设备反馈时间与主机接收时间，处理断连、超时、限力及急停，并提供实际设备支持的能力。当前版时间推进、规划和绘图针对仿真。

## 回看脚本输出

在 **运行分析 → 实验 → 完整脚本控制台** 可以搜索已经滚出编辑器的输出。选 stdout 或 stderr 后可单独导出 UTF-8 文本。新记录保留空行、未换行的尾部和超过 4096 字的行。旧记录的来源显示为“旧记录”，导出时每个旧片段补一个换行。这些筛选仅改变显示，导出涵盖所选来源的全部文本。

## 脚本测量与标记

`arm.measure(name, value, unit="")` 在当前仿真时刻保存一个实数。同一段内同名测量使用相同单位，`arm.reset()` 后可以重新选择单位。缺测传 `None`。布尔值、无穷和 NaN 会抛出 `ValueError`。名称与单位均支持中文。同一时刻可保存多条测量。

`arm.mark(name)` 记录具名事件，F5 与终端 `--record` 还会保留这一刻的三维姿态。两个调用都返回含 `time` 的字典。按指令推进时，测量和记号自身不推进仿真。普通终端模式可读取返回值，加 `--record` 后可从界面回读。

R2 的 `06_observe_motion.py` 从当前现场开始，在 200 ms 内记录六个位移读数和两次事件标记。打开 **运行分析 → 实验 → 脚本测量与标记**，选择分段与通道。表格保留重复时刻、缺失值与该段的标记。图中圆点是实际读数，底部叉号是缺测。选中表格行并点 **在三维中查看** 可定位时间；在相邻姿态之间显示的插值可在回放窗口关闭。**导出所有段 CSV** 会按原上报顺序写出段号、仿真秒、名称、单位与可用性。
