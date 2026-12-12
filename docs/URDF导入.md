# 从 URDF 导入机械臂

从 **模型 → 导入机器人描述（MJCF / URDF）** 选择文件。可以先打开随附的[旋转腕和平行夹爪](../assets/import/rotary_gripper.urdf)。选择 `right_finger` 可观察单侧指尖，选择 `tool0` 可观察夹爪中心。末端参考点放在所选连杆原点，导入后仍可通过“模型 → 设置末端参考点”调整。

示例中的 `wrist` 为连续旋转轴。导入窗口要求为这次仿真指定有限工作范围，默认建议 −180° 到 +180°。`jaw` 是独立滑轴，`paired_jaw` 按相反方向跟随。关节控制区中给 `jaw` 设定 12 mm，并点“开始”，可看到两指同步张开。F5 运行脚本时使用 SI 单位。

```python
arm.reset()
arm.trajectory([(0.9, {"wrist": 0.55, "jaw": 0.012})])
print(arm.joints()["paired_jaw"]["value"])
```

## 模型、驱动和资源

导入器读取单一固定基座的 URDF 关节树，支持 fixed、revolute、continuous、prismatic，以及同单位关节的线性 mimic。连续轴工作窗由用户指定。活动关节的力矩或推力、速度以及有界轴的上下限须给出正确定义。URDF 的原点 XYZ、固定轴 RPY、惯量、碰撞几何与可视几何由 MuJoCo 解析。在零点落在限位外时，工作台同时换算初态和连杆基准，使输入角度或位移仍对应原 URDF 坐标。联动关节只对主轴提供独立控制。[ROS 关节与联动](https://control.ros.org/rolling/doc/ros2_control/hardware_interface/doc/joints_userdoc.html) · [MuJoCo 建模](https://mujoco.readthedocs.io/en/stable/modeling.html#urdf-extensions)

URDF 描述的 `effort` 用于执行器力矩或推力限幅，`velocity` 保存在转换后 MJCF 的 `actuator/position.user` 第一个数值中，供规划读取。脚本直接发送位置目标时需要自行安排合适的时长。位置增益由导入窗口设定，阻尼比为 1，这些参数供仿真调试。未提供惯量时由 MuJoCo 根据可用于惯量估算的几何体计算。真实机器人控制器配置需单独对照。

基本几何、STL、OBJ 和 RGBA 材质可直接导入。普通网格路径相对 URDF 所在目录解析。`package://名称/路径` 从上级含同名 `package.xml` 的包或 `AMENT_PREFIX_PATH/share` 所指向的安装包读取。原始文件保留在原处，工作台将使用的网格复制进工程，生成可以继续编辑的本地 MJCF。

若源文件是 Xacro，请在原 ROS 工程中先展开为 URDF。含浮动/平面关节、软限位或纹理材料的模型会提示需转换的内容。对含 Gazebo、transmission 或 ros2_control 扩展的文件，导入日志列出跳过的扩展名称。

## 导入验证

- **平行夹爪。** 桌面导入后从工程指令执行 0.55 rad 和 12 mm 目标，腕轴反馈 0.549925 rad，两指反馈约 +12.000 和 −12.015 mm。三组姿态与直接从源 URDF 计算的位置相差最多 0.000009 mm。另验证包路径、同名不同缩放的网格以及移走原包后的重开。实窗 · 数据
- **七轴 KUKA iiwa。** 用固定版本的公开模型及 16 个原始网格实测，七个独立轴均可发送目标。三组姿态与 URDF 坐标链的最大末端差为 2.42 × 10⁻¹² m。混合关节轨迹执行并等待 1 s 后，最大跟踪偏差为 0.0121 rad。此数值描述所选仿真增益下的跟踪。[公开模型](https://github.com/bulletphysics/bullet3/blob/d3afe76132fc76b0f9b2359cbaef47a3766e7fbb/data/kuka_iiwa/model.urdf) · 实际渲染 · 数据

```powershell
.\.venv\Scripts\python.exe checks\urdf_import.py
.\.venv\Scripts\python.exe checks\urdf_import.py --kuka
```

第二条命令联网获取固定版本的 KUKA 测试素材到临时目录，第一条使用本地文件。
