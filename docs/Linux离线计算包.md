# 在没有显示设备的 Linux 上运行

这个 ZIP 提供 V2 J1/J2 裸臂、仿真程序、NumPy、MuJoCo 核心库和离线构型双图。使用本机的 **Linux x86-64 CPython 3.12** 运行，不需要桌面、网络、pip、管理员权限或已经配置的虚拟环境。包内原生库为 manylinux x86-64 构建。macOS、ARM 和 Windows 有不同的原生库，此包只面向上述 Linux 环境。

解压成独立目录，保留文件之间的相对位置。在解压出的 ArmStudioComputeLinux 目录打开终端，第一次运行可以校验文件，跑一段自带的手柄输入，再存一个可拖动的构型图。下面的导出命令要使用新的文件名。

~~~sh
sh compute.sh verify
sh compute.sh tape
sh compute.sh space --start-deg -35 80 --end-deg 55 80 --compare-paths --samples 81 --output "$HOME/v2-routes.json"
sh compute.sh chart "$HOME/v2-routes.json" --output "$HOME/v2-routes.html"
~~~

需要改变大臂孔位或底座时，可以完全在终端另存一个工程，再对新尺寸计算。下面保留原模板，取 320 mm 的肩肘孔距，平移底座并绕其 XYZ 轴设置三个欧拉角（度）。小臂仍为原装 250 mm 裸端面。

~~~sh
sh compute.sh layout examples/V2_J1_J2 "$HOME/V2-320" --upper-mm 320 --base-mm 25 -130 50 --base-deg 10 0 20
sh compute.sh space "$HOME/V2-320" --start-deg 15 75 --end-deg 65 75 --samples 81
~~~

如果系统有多个 Python，可先设置环境变量，例如运行 <code>export ARMSTUDIO_PYTHON=/usr/bin/python3.12</code>。打开生成的 HTML 可以对照世界圆弧和关节直线。也可以将它拷到另一台有浏览器的电脑，查看图时无需安装 ArmStudio。

## 让其他程序接手

子进程运行 <code>sh compute.sh stdio</code> 后，可以通过标准输入输出传送一行一条的 JSON。命令从项目的初始姿态开始，不需要创建项目文件；下例只控制独立的仿真进程。

~~~sh
printf '%s\n' '{"id":1,"op":"describe"}' '{"id":2,"op":"step","count":100,"target_rad":{"J1":0.7}}' '{"id":3,"op":"close"}' | sh compute.sh stdio
~~~

要编写自己的 Python 程序，使用 <code>sh compute.sh python /路径/程序.py</code>；程序里可导入 <code>from studio.headless import open_project, freeze</code>。这个入口保留调用方当前目录，并为派生的脚本进程选择包内计算库。只读模板在 <code>examples/V2_J1_J2</code>；新建个人工程可用 <code>sh compute.sh copy "$HOME/我的裸臂"</code>。详见[本地进程协议](无渲染本地进程接口.md)及[无显示客机复验](Linux无显示虚拟机复验.md)。

运行 <code>sh compute.sh python -c 'import numpy,mujoco; print(numpy.__file__,mujoco.__file__)'</code> 可检查原生库是否来自包内 vendor 目录。包内保留这两个发行库的原始许可。ZIP 旁的 SHA-256 用于校验下载或复制，verify 按内部文件清单逐一核对解压后的内容。

如果外部 Python 程序希望保持自己的解释器和依赖，可以把包内的 [step_client.py](../studio/step_client.py) 单独复制过去。把 `StepClient(..., runtime=包目录)` 指向这里，客户端会启动 `sh compute.sh stdio`，只有模拟进程加载 MuJoCo。[Python 客户端的超时、正常关闭与现场保存约定](Python标准库步进客户端.md)
