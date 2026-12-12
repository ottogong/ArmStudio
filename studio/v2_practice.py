"""Reproducible V2 exercises, created only inside a new personal example copy."""
from math import cos, pi, radians, sin

from .scene import make_object


PRACTICES = {
    "detour": ("在构型图上比较直线和绕行",
               "让裸臂绕开立柱到达 J1 65°、J2 80°。先点“搜索绕行”，再点“在构型图中查看”。"),
    "spaces": ("同起终点的关节直线与端面直线",
               "两条路线都用原装裸臂。拖动滑块观察半程时端面相距多少，再切换当前预览路线。"),
    "controller": ("手柄靠近挡块",
                   "点启用并运行，从左摇杆圆点向右拖。观察预计时间和红叉，再向左拖看提示消失。"),
    "teaching": ("把三秒双轴示教改成 Python",
                 "从一段软件生成的双轴示教开始。调整关键帧数量或角度，检查误差后导出可运行的脚本。"),
    "encoder": ("看编码器断流和恢复",
                "软件回环会产生两轴读数。点模拟断流，再恢复发帧，观察三维观测臂和数据来源。"),
    "loaded": ("选做 · 比较带载碰撞和限速",
               "仅此练习在临时工程的端面加 1.5 kg 试验质量。先试走原速，再打开 02 限速，比较碰撞与余动。"),
}


def add_post(project,name,pos,size):
    post=make_object(name,"obstacle")
    post.update(pos=list(pos),size=list(size))
    project.data["scene"].append(post)


def detour_post(project):
    # At the midpoint of the joint segment the post lies 218 mm along the forearm.
    shoulder,elbow=radians(47.5),radians(87.5)
    x=.3*cos(shoulder)+.218*cos(shoulder+elbow)
    y=-.15+.3*sin(shoulder)+.218*sin(shoulder+elbow)
    add_post(project,"survey_post",(x,y,.115),(.016,.016,.1))
    project.data.setdefault("transmission",{})["payload_kg"]=0.
    project.data["planning_targets"]={"J1":radians(65),"J2":radians(80)}


def load_post(project,kg=1.5):
    add_post(project,"trial_post",(.336,.133,.07),(.012,.012,.14))
    project.data["transmission"]=dict(enabled=True,payload_kg=kg)
    return [(.8,dict(J1=radians(10),J2=radians(75)))]


def load_tables(project):
    """Two ordinary .waypoints.json files, using the signature of the compiled copy."""
    from .control import Session
    from .waypoints import Plan
    points=load_post(project)
    with Session(project) as s:
        for title,limits in (("01 原速",{}),("02 限速",{"J1":{"speed":.25}})):
            path=project.root/"motions"/(title+".waypoints.json")
            Plan(s.waypoint_model(),points,limits=limits).save(path)


def example_teaching(project):
    from .control import Session
    with Session(project) as s:
        s.teach.start()
        s.start()
        for step in range(60):
            phase=step*2*pi/60
            for name,deg in (("J1",30+19*sin(phase)),("J2",95+13*sin(2*phase))):
                s.set_target(name,radians(deg))
            s.wait(.05)
        s.teach.stop("练习示教结束 · 软件产生的关节目标")
    return s.teach.last_record


def prepare(project,kind):
    title,guide=PRACTICES[kind]
    if kind=="detour":
        detour_post(project)
    elif kind=="spaces":
        add_post(project,"对照立柱",(.2954423259,.1460944533,.12),(.008,.008,.08))
        project.data.setdefault("transmission",{})["payload_kg"]=0.
    elif kind=="loaded":
        load_tables(project)
    elif kind=="controller":
        add_post(project,"guard",(.040,.215,.070),(.028,.032,.14))
    elif kind=="teaching":
        example_teaching(project)
    extra = {
        "spaces":"肩角从 −35° 到 55°，肘角起终点都是 80°。蓝色实线是当前预览，棕色虚线是对照。关节角直线插值时，端面走圆弧；强制端面走直线时，肘角中途必须变化。此练习不运行驱动或写入路点。",
        "detour":"两轴从 (30°, 95°) 起步，裸型材端面距肘轴 250 mm，附加质量为 0 kg。点 **搜索绕行 → 在构型图中查看**，再点 **碰撞图**，观察折线如何避开立柱对应的角度。返回 **工具 → 路径试算…**，在 **在构型图中查看** 旁的小箭头选 **查看原关节直线**。右侧 **清除** 的小箭头中可选 **定位首个受阻构型**，查看是哪两个零件接触。滑块可同时显示 J1/J2 和端面的世界 XYZ。查看时现场保持暂停。",
        "loaded":"在下方点 **整段试走**。原速预计在 0.944 s 接触，命令在 0.8 s 结束。点 **对照 → 记为基准试走**。收起时间轴，点 **路点表** 右边的小箭头，选 **02 限速**，再点 **整段试走**。它限制 J1 速度为 0.25 rad/s。在 **对照 → 和基准比较** 可用同一时间轴比较速度和偏差。两份草稿都可以自由另存、改用时或导出 Python。",
        "controller":"默认 LX 控制 J1。第一次可以只向右轻推，熟悉后再推到最大。预计接触是保持这次输入的几何预测，松开会回中，不提供自动停车。可在 **工作区 → 手柄面板** 重新打开。实体手柄需另外选择设备。",
        "teaching":"这段练习用软件产生目标，经仿真记录器生成，不含实物数据。在 **工具 → 示教转路点 / Python** 调整关键帧容差，可再把结果送到路点表。打开编程工作区按 F5 可运行导出的 Python。也可以关闭对话框，录制自己的手柄动作再比较。",
        "encoder":"这里会打开 **工具 → 编码器实时对照** 的软件回环。没有连接实体串口。如想保留观察过程可点 **录制 RX**，结束后从 **历史 RX** 打开记录。历史记录与当前模拟读数都有来源标签。"
    }[kind]
    # Fresh copies only. Protect an unexpected user-authored file of the same name.
    with (project.root/"练习说明.md").open("x",encoding="utf8") as f:
        f.write(f"# {title}\n\n{guide}\n\n{extra}\n\n这是独立的个人工程。运行和保存不会修改原来的 V2 工程。参数为仿真估算。\n")


def activate(host,kind):
    title,guide=PRACTICES[kind]
    host.workspace.select("observe")
    if kind=="detour":
        window=host.show_tool("planning")
        window.detail.setText(guide+" 按钮旁的小箭头可选择原关节直线。")
        window.search_button.setFocus()
    elif kind=="spaces":
        dock=host.show_tool("cspace")
        dock.show_segments(dock.snapshot(),[(radians(-35),radians(80)),(radians(55),radians(80))],"比较起终点")
        host.tip_drag.frame_plane(dock.world,activate=False)
        dock.slider.setValue(40)
        dock.comparison.start()
    elif kind=="loaded":
        table=host.show_tool("waypoints",draft=True)
        path=host.project.root/"motions"/"01 原速.waypoints.json"
        if not table.open_path(path):
            raise ValueError(table.status.text())
        table.table.selectRow(0)
    elif kind=="controller":
        host.show_tool("gamepad",dock=True)
    elif kind=="encoder":
        enc=host.show_tool("encoder_live")
        enc.demo()
    elif kind=="teaching":
        from PySide6.QtCore import Qt
        from .workbench_teach import TeachExportDialog
        dialog=TeachExportDialog(host)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.open()
    host.log(title+" · "+guide)
    host.statusBar().showMessage(guide,15000)
