"""工程脚本可用的 arm 接口、单位和补全上下文。仅从运行环境读取元数据。"""
import ast
from dataclasses import dataclass
from functools import lru_cache
import inspect
from io import StringIO
from math import degrees, radians
import re
import tokenize

from .scripting import _RemoteArm
from .hardware.api import Robot


HELP = {
    "begin_live_jog": "打开仿真手柄点动会话。path 是本机快照路径，rates 指定轴与满杆 rad/s，lead 是相对反馈最大领先角 rad。通常使用示例中的 run_joint_jog 管理整次点动。",
    "update_live_jog": "处理本机手柄样本、对应原始快照和状态说明。会话按回中、使能与新鲜度决定是否更新仿真目标。一般由 run_joint_jog 连续调用。",
    "end_live_jog": "释放本次手柄点动和反馈文件。由该会话控制的轴在结束时保持反馈位置。其他控制者较新的关节目标会保留。",
    "robot": "读取机器人连杆、关节和末端定义。",
    "joints": "按名称读取关节反馈、目标、速度和限位。转动轴为 rad，滑动轴为 m。主动轴的 drive 包含实际输出、机械功率与复位后累计机械功。",
    "transmission": "读取 V2 双轴裸臂的传动参数。传入 settings 字典会复位仿真并修改本会话。端点负载 payload_kg 用 kg，J1、J2 的齿隙用 rad，速度和加速度用 rad/s、rad/s²，力矩用 N·m。",
    "waypoint_model": "读取当前编译模型指纹、关节名称与单位，用于校验路点是否适配。",
    "configuration_segment": "只读采样双轴构型空间的一段直线。起点和终点各含两个弧度值，按基座到端面的主动转轴排序。samples 含首末点。结果含关节 q、世界 XYZ（m）与该姿态的接触，可在无渲染模式使用。",
    "compare_paths": "冻结当前现场，对照关节直线 joint 与裸端面直线 cartesian。两轴角度为 rad，世界 XYZ 为 m。samples 取 2 至 10000，names 可指定两个主动转轴及顺序。先查两项的 ok、first_blocked 和 failure；本调用只计算，不会移动机械臂。",
    "state": "读取当前仿真秒、末端、关节、物体、接触和命令时间。",
    "pose": "读取末端的世界位置（m）和四元数（w, x, y, z）。",
    "frames": "取同一步的坐标系快照。用 .names 枚举、.pose() 读取相对位姿、.transform_point() 和 .transform_direction() 换算点和方向。相机采用 OpenCV 轴。",
    "measure": "在当前仿真时刻记录自定义数值。给出名称、数值、单位，缺测用 None；运行分析可看原始测量与导出 CSV。",
    "mark": "在当前仿真时刻留下具名事件，可在运行分析的脚本测量中定位。",
    "draw_rect": "在世界 XY 平面画矩形，同名更新。dashed=True 画虚线边框，zone=False 仅在三维视图标注，适合显示试夹时的手指位置。中心、完整边长、z 和线宽 width 用 mm，边框向内绘制。angle 用度，俯视逆时针为正。color 用颜色名或 0 到 1 的 RGB 三元组。fill 为填充不透明度，0 只画边框。",
    "clear_rects": "传 name 清除一个矩形，或用非空 prefix 按名称前缀批量清除，两者不能同时指定。无参数时清除全部矩形，也可用「场景 → 清除脚本画框」清空。重置仿真和同步方块会保留标注。",
    "draw_cspace": "在「场景 → 双轴构型空间」显示 grid[i][j]。origin 和 step 用度，x、y 用世界毫米。返回各区域内符合限位和死区约束的格点列表，跳过 zone=False 的矩形。blocks 可提供方块角度。zone_fill 默认沿用各矩形的 fill，0 只画轮廓，1 不透明。",
    "draw_cspace_points": "在双轴构型空间标出一组点。传入两轴角度对（度），或带 i、j 的格点。格点默认沿用最近一次绘制网格的 origin 和 step。可用颜色名或 0 到 1 的 RGB 三元组。",
    "draw_cspace_path": "按顺序连接两轴角度对（度）或带 i、j 的格点，格点默认沿用最近网格的 origin 和 step。在双轴构型空间选「图层 → 预览路径」查看三维姿态。画线不会执行运动或检查碰撞。",
    "clear_cspace": "清除指定名称的自定义构型图层。省略名称会清除全部自定义构型图层，保留三维矩形和原生碰撞图。",
    "set_dead_zone": "替换会话死区。radius 是半径（mm），默认圆心跟随肩轴，也可给世界 XY 的 center（mm）。j1、j2 和可选 j3 是末端链前三根主动转轴的允许范围（度），取与模型限位的交集。j3 需要同心腕轴。返回实际范围和裁剪轴。双轴图只显示前两轴，试算检查腕角。直接写关节命令不受此约束。",
    "get_dead_zone": "读取当前会话的有效死区。返回 center、radius（mm）、j1、j2、j3（度）和 clipped 裁剪轴列表。双轴模型的 j3 为 None。未设置死区或已清除时返回 None。",
    "clear_dead_zone": "清除自定义禁入圆和角度范围，恢复模型原始限位。也可用「场景 → 清除自定义死区」。",
    "contacts": "读取当前接触对及几何距离（m），负值代表穿入。",
    "set_target": "发送一个主动关节的位置目标。转动轴用 rad，滑动轴用 m；wait 或 step 后读取实际反馈。",
    "trajectory": "路点为（相对秒数，关节目标字典）。可选 limits 按主动轴指定 speed 和 acceleration，单位为 rad/s、rad/s² 或 m/s、m/s²。会按实际驱动起点延长必要的段。",
    "preview_trajectory": "在当前现场副本上试走路点。ok 表示完整走完且未发现碰撞或越限。duration / elapsed 用 s，末端误差用 m。max_samples 为 0 至 600，settle_s 为末指令后的观察秒数。",
    "plan_position": "输入末端世界 XYZ（m）、时长（s）和位置容差（m），返回 ok、reason 和 points。",
    "plan_pose": "输入末端世界 XYZ（m）与世界四元数 wxyz。分别核对位置（m）、朝向（rad）并检查冻结场景的关节直线路径；通过后可提交 points。",
    "wait": "推进指定仿真时长，单位 s。",
    "step": "推进一个工程设定的固定物理步。",
    "reset": "将仿真重置到 0 秒，速度清零。positions 指定主动关节位置与目标（rad 或 m）。blocks 用方块名指定世界坐标 (x 毫米, y 毫米, 俯视角度)，保留初始高度。其余关节和物体恢复工程初态。仅本次生效，摆放前请自行检查相交与边界。",
    "pause": "暂停当前仿真。",
    "start": "启动当前仿真。",
    "stop": "停止仿真并取消后续轨迹。",
    "sensors": "按名字读取最近的传感器采样。time 为仿真秒，value 的单位见 unit。",
    "board_encoders": "读取本工程串口监视器共享的 MT6701 帧。board_ms 为板上时钟，age_s 为主机帧龄，轴角单位 rad。record=True 时记录新帧或状态变化。",
    "cameras": "按名字列出工程相机、安装和分辨率。",
    "capture": "按相机名返回同一步的彩色图、内参和状态。depth=True 同时读取米制深度。",
    "capture_set": "一次调用冻结一个物理步。从 frames 按相机名称读取 BGR、可选米制深度和各自外参，顶层包含共同的 time、joints 和 sensors。",
    "start_recording": "按仿真时钟开始相机采集，fps 单位为帧/秒，返回工程内的录像路径。",
    "stop_recording": "结束脚本发起的相机采集并返回录像结果。",
    "project_dir": "返回当前工程根目录的绝对路径字符串。",
    "read_input": "从工程相对路径读取 bytes。F5 和 --record 会归档实际返回的数据文件，可在运行分析中校验和导出。",
    "show_image": "在桌面预览项目脚本中的 OpenCV BGR 图像。",
}


def methods(cls=_RemoteArm):
    out={}
    for name,func in inspect.getmembers(cls,inspect.isfunction):
        if not name.startswith("_"):
            signature=inspect.signature(func)
            out[name]=signature.replace(parameters=list(signature.parameters.values())[1:])
    return out


METHODS=methods()
ROBOT_METHODS=methods(Robot)
ROBOT_HELP={n: inspect.getdoc(getattr(Robot,n)) for n in ROBOT_METHODS}
from .experiment_help import API as EXPERIMENT_API, member as _EXPERIMENT_MEMBER
_ROBOT_MEMBER=re.compile(r"(?<![\w.])robot\s*\.\s*(?P<stem>[a-zA-Z_]\w*)?\Z")
_HEAD=r"(?<![\w.])arm\s*\.\s*"
_QUOTED=r"(?P<quote>['\"])(?P<stem>(?:\\[^\r\n]|(?!(?P=quote))[^\\\r\n])*)\Z"
_CALL=re.compile(_HEAD+r"(?P<api>set_target|capture|start_recording|frames)\s*\(\s*(?:names?\s*=\s*)?"+_QUOTED)
_RESET=re.compile(_HEAD+r"(?P<api>reset)\s*\(\s*(?:positions\s*=\s*)?\{(?P<entries>[^{}]*,)?\s*"+_QUOTED)
_BLOCKS=re.compile(_HEAD+r"reset\s*\(\s*(?:(?:positions\s*=\s*)?(?:\{[^{}]*\}|\w+)\s*,\s*)?"
                   r"(?P<api>blocks)\s*=\s*\{(?P<entries>[^{}]*,)?\s*"+_QUOTED)
_GET=re.compile(_HEAD+r"(?P<api>joints|sensors|cameras|transmission)\s*\(\s*\)\s*\[\s*"+_QUOTED)
_GEAR=re.compile(_HEAD+r"""(?P<api>transmission)\s*\(\s*\)\s*\[\s*(?P<q>['"])(?P<axis>J[12])(?P=q)\s*\]\s*\[\s*"""+_QUOTED)
_MEMBER=re.compile(_HEAD+r"(?P<stem>[a-zA-Z_]\w*)?\Z")


@lru_cache(maxsize=4)
def _code_at(before):
    """用 Python 的词法器识别前缀，排除字符串、注释、未闭合的字符串。"""
    sentinel="__armstudio_caret__"
    line=before.count("\n")+1
    bad_quote_line=0
    try:
        for token in tokenize.generate_tokens(StringIO(before+sentinel).readline):
            if token.type==tokenize.ERRORTOKEN and token.string in ("'",'"'):
                bad_quote_line=token.start[0]
            if token.start==(line,len(before.rsplit("\n",1)[-1])):
                return token.type==tokenize.NAME and token.string==sentinel and bad_quote_line!=line
    except (tokenize.TokenError,SyntaxError):
        pass
    return False


@dataclass
class Context:
    kind: str
    prefix: str
    left: str
    right: str
    prepend: str=""
    axis: str=""
    used: tuple=()

    def replacement(self,name,after):
        if self.kind in EXPERIMENT_API:
            signature = EXPERIMENT_API[self.kind][name][0]
            if not signature or after[len(self.right):].lstrip().startswith("("):
                return name, len(name)
            return name+"()", len(name)+int(signature=="()")+1
        if self.kind not in ("method","robot_method"):
            text=repr(name)
            return text,len(text)
        text=self.prepend+name
        if after[len(self.right):].lstrip().startswith("("):
            return text,len(text)
        text+="()"
        catalogue = ROBOT_METHODS if self.kind == "robot_method" else METHODS
        return text,len(text)-int(bool(catalogue[name].parameters))


def context(before,after="",explicit=False):
    match = _EXPERIMENT_MEMBER.search(before)
    if match and _code_at(before[:match.start()]):
        stem = match.group("stem") or ""
        return Context(match.group("kind"), stem, stem, re.match(r"\w*", after).group())
    for pattern in (_CALL,_RESET,_BLOCKS,_GET,_GEAR,_MEMBER,_ROBOT_MEMBER):
        m=pattern.search(before)
        if m is None:
            continue
        if not _code_at(before[:m.start()]):
            return None
        stem=m.group("stem") or ""
        if pattern is _ROBOT_MEMBER:
            return Context("robot_method",stem,stem,re.match(r"\w*",after).group())
        if pattern is _MEMBER:
            return Context("method",stem,stem,re.match(r"\w*",after).group())
        quote=m.group("quote")
        used=()
        try:
            prefix=ast.literal_eval(quote+stem+quote)
            if pattern in (_RESET, _BLOCKS) and m.group("entries"):
                # 只在字典键处补全，排除位置表达式中函数参数之间的逗号。
                entries=ast.parse("{"+m.group("entries")+"}",mode="eval").body
                if not isinstance(entries,ast.Dict):
                    return None
                used=tuple(k.value for k in entries.keys if isinstance(k,ast.Constant))
        except (SyntaxError,ValueError):
            return None
        # A matching teammate or IDE may have already inserted the closing quote.
        end=re.match(r"(?:\\.|[^\\\r\n"+re.escape(quote)+r"])*"+re.escape(quote),after)
        return Context(m.group("api"),prefix,quote+stem,end.group() if end else "",
                       axis=m.group("axis") if pattern is _GEAR else "",used=used)
    if explicit and (not before or re.search(r"[\s=(,\[]\Z",before)):
        if _code_at(before):
            return Context("method","","","","arm.")
    return None


def _flat_blocks(session):
    for item in session.project.data.get("scene", []):
        if item["kind"]=="block" and not any(item.get("euler",[0,0,0])[:2]):
            yield item


def candidates(ctx,session):
    if ctx.kind in EXPERIMENT_API:
        return [(k, k+sig, help_text) for k,(sig,help_text) in EXPERIMENT_API[ctx.kind].items()
                if k.startswith(ctx.prefix)]
    if ctx.kind=="robot_method":
        return [(n,n+str(sig),ROBOT_HELP[n]) for n,sig in ROBOT_METHODS.items() if n.startswith(ctx.prefix)]
    if ctx.kind=="method":
        return [(n,n+str(sig),HELP.get(n,"")) for n,sig in METHODS.items() if n.startswith(ctx.prefix)]
    if ctx.kind=="transmission":
        try:
            config=session.transmission()
        except ValueError:
            return []
        if ctx.axis:
            config=config[ctx.axis]
        hints={"enabled":"启用传动", "payload_kg":"端点负载 kg", "J1":"肩轴", "J2":"肘轴",
               "backlash_rad":"齿隙 rad", "speed_rad_s":"速度 rad/s",
               "acceleration_rad_s2":"加速度 rad/s²", "torque_nm":"力矩上限 N·m"}
        return [(k,k,hints.get(k,"")) for k in config if k.startswith(ctx.prefix)]
    if ctx.kind=="blocks":
        return [(s["name"],s["name"],"世界坐标 (x mm, y mm, 角度 °)")
                for s in _flat_blocks(session)
                if s["name"].startswith(ctx.prefix) and s["name"] not in ctx.used]
    if ctx.kind in ("set_target","reset","joints"):
        out=[]
        for name,j in session.joints().items():
            if not name.startswith(ctx.prefix) or name in ctx.used or (ctx.kind!="joints" and j["target"] is None):
                continue
            unit="rad" if j["kind"]=="hinge" else "m"
            out.append((name,name,f"{j['minimum']:.5g} 至 {j['maximum']:.5g} {unit}"+(" · 从动" if j["target"] is None else "")))
        return out
    if ctx.kind=="sensors":
        return [(n,n,str(s.get("unit",""))) for n,s in session.sensors().items() if n.startswith(ctx.prefix)]
    if ctx.kind=="frames":
        return [(n,n,"工程坐标系") for n in session.frames().names if n.startswith(ctx.prefix)]
    return [(n,n,f"{c['width']} × {c['height']}") for n,c in session.cameras().items() if n.startswith(ctx.prefix)]


def _cspace_example(name, session):
    from .configuration_space import default_axes
    axes = default_axes(session.engine)
    if len(axes) != 2:
        return ""
    zone = session.engine.dead_zone
    if zone and zone.names[:2] == axes:
        bounds = zip(zone.low[:2], zone.high[:2])
    else:
        joints = session.engine._joints
        bounds = [(joints[n].minimum, joints[n].maximum) for n in axes]
    # 在可用角度范围内取样，避开角度和弧度互转时的端点舍入。
    spans = [(degrees(lo), degrees(hi - lo)) for lo, hi in bounds]
    origin = tuple(round(lo + span / 8, 9) for lo, span in spans)
    step = tuple(round(span / 16, 9) for _, span in spans)
    if name == "draw_cspace":
        return ('from math import radians\n'
                'from types import SimpleNamespace\n'
                f'origin, step = {origin!r}, {step!r}  # 度\n'
                'grid = []\n'
                'for i in range(13):\n'
                '    a = radians(origin[0] + i * step[0])\n'
                '    b = radians(origin[1])\n'
                '    end = radians(origin[1] + 12 * step[1])\n'
                '    line = arm.configuration_segment((a, b), (a, end), samples=13)\n'
                '    row = []\n'
                '    for j, sample in enumerate(line["samples"]):\n'
                '        x, y, _ = sample["xyz"]\n'
                '        row.append(SimpleNamespace(i=i, j=j, x=x*1000, y=y*1000, ids=[]))\n'
                '    grid.append(row)\n'
                'center = grid[6][6]\n'
                'center.ids.append("R1")  # 示意标记\n'
                'arm.draw_rect("示例区", (center.x, center.y), (120, 80), "cyan", angle=15, fill=0.2)\n'
                'zones = arm.draw_cspace("示例网格", grid, origin=origin, step=step, zone_fill=0.35)\n'
                'print("示例区内的格点数", len(zones["示例区"]))')
    points = [(round(origin[0] + i * step[0], 9), round(origin[1] + j * step[1], 9))
              for i, j in ((2, 3), (6, 9), (10, 6))]
    title, color = ("示例点", "orange") if name == "draw_cspace_points" else ("示例路径", "green")
    return (f'points = {points!r}  # 两轴角度，单位为度\n'
            f'arm.{name}("{title}", points, color="{color}")')


def robot_example(name):
    if name == "execute":
        return ('# VirtualCartesianRobot · 仅用于已授权的虚拟设备\n'
                'status = robot.status()\n'
                'if status["device_id"] == "cartesian" and status["is_mock"] and status["script_allowed"]:\n'
                '    robot.execute("move_xyz", x=40, y=20, z=10, feed=80, confirmed=True)\n'
                '    print(robot.wait())')
    if name in ("status", "capabilities", "joints", "motion_profile", "presets"):
        return f"print(robot.{name}())"
    calls = {
        "test_joint": '1, "A", 32, 12, "ramp", both=False',
        "test_line": "angle=90, distance=35",
        "test_elbow": '160, 10, "ramp"',
        "test_leg": '"A", 4, "quintic"',
        "test_circle": '5, "quintic", mounted=False',
        "test_sweep": '15',
    }
    # F1 samples never grant or assume physical-device permission.
    code = ["# 仅用于已授权的模拟设备", 'if robot.status()["is_mock"] and robot.status()["script_allowed"]:']
    if name in ("hold", "test_line", "test_elbow", "test_leg"):
        code += ["    import time", "    robot.hold(confirmed=True)", "    time.sleep(1.1)"]
    if name == "wait":
        name = "test_joint"
    if name in calls:
        code += [f"    robot.{name}({calls[name]}, confirmed=True)", "    print(robot.wait())"]
    code.append("    robot.stop()" if name == "stop" else "    robot.release()")
    return "\n".join(code)


def example(name,session):
    if name in ("begin_live_jog","update_live_jog","end_live_jog"):
        from .configuration_space import default_axes
        axes=default_axes(session.engine)
        if len(axes)!=2:
            return ""
        return ("from pathlib import Path\nfrom math import radians\n"
                "from studio.gamepad_input import run_joint_jog\n"
                'source = Path(arm.project_dir()) / "input/gamepad-state.json"\n'
                f'rates = {{"LX": ({axes[0]!r}, radians(25)), "LY": ({axes[1]!r}, radians(20))}}\n'
                'run_joint_jog(arm, source, rates, duration=3, model="软件点动", lead=radians(2))')
    if name in ("configuration_segment", "compare_paths"):
        chain=[n for n in session.engine.tip_chain if session.engine._joints[n].kind=="hinge"
               and session.engine._joints[n].actuator is not None][:2]
        if len(chain)!=2:
            return ""
        setup = ('from math import radians\n'
                'joints = arm.joints()\n'
                f'start = [joints[n]["value"] for n in {chain!r}]\n'
                f'axis = joints[{chain[0]!r}]\n'
                'end = [min(axis["maximum"], start[0]+radians(15)), start[1]]\n')
        if name == "compare_paths":
            return (setup + f'result = arm.compare_paths(start, end, samples=33, names={chain!r})\n'
                    'for name in ("joint", "cartesian"):\n'
                    '    route = result[name]\n'
                    '    print(name, "自由且到达", route["ok"], "首个受阻采样", route["first_blocked"])\n'
                    '    if route["failure"]:\n'
                    '        print(route["failure"]["message"])')
        return (setup + 'path = arm.configuration_segment(start, end, samples=33)\n'
                'print("关节顺序", path["names"], "末端 XYZ (m)", path["samples"][-1]["xyz"])')
    if name=="transmission":
        try:
            session.transmission()
        except ValueError:
            return ""
        return ('from math import radians\n'
                'config = arm.transmission()\n'
                'print("传动已启用", config["enabled"], "端面附加质量 kg", config["payload_kg"])\n'
                'print("J1 齿隙 rad", config["J1"]["backlash_rad"])\n'
                'try_slow_j1 = False  # 改成 True 会复位仿真，并在本会话试用 18°/s 限速\n'
                'if try_slow_j1:\n'
                '    if config["payload_kg"] != 0:\n'
                '        raise ValueError("此限速示例用于 0 g 裸臂，已保留当前传动设置。")\n'
                '    arm.transmission({"enabled": True, "J1": {"speed_rad_s": radians(18)}})\n'
                '    # 在这里加入试车动作。\n'
                '# 试车结束后可用 arm.transmission(config) 恢复参数并复位。')
    if name=="measure":
        return 'arm.measure("末端高度", arm.pose()["pos"][2], "m")'
    if name=="mark":
        return 'arm.mark("开始观察")'
    if name=="set_dead_zone":
        from .planar_motion import PlanarArm
        try:
            wrist = len(PlanarArm(session.engine).angle_limits) >= 3
        except ValueError:
            wrist = False
        j3 = ', j3=(-90, 90)' if wrist else ''
        return ('# 半径用毫米，角度范围用度。同心腕轴可用 j3 限制。\n'
                f'zone = arm.set_dead_zone(radius=120, j1=(-45, 110), j2=(30, 160){j3})\n'
                'print("实际死区和角度范围", zone)\n'
                '# 运行结束后点击「拖动末端」和「全域」')
    if name=="get_dead_zone":
        return ('zone = arm.get_dead_zone()\n'
                'print("当前死区", zone)\n'
                'if zone is not None and zone["j3"] is not None:\n'
                '    print("腕轴允许角度", zone["j3"])')
    if name=="clear_dead_zone":
        return 'arm.clear_dead_zone()'
    if name=="draw_rect":
        return ('# 在 (0, 150) 两侧画一对试夹框，中间留出 50 mm\n'
                'arm.clear_rects(prefix="示例试夹/")\n'
                'for side, x in (("左", -38.5), ("右", 38.5)):\n'
                '    arm.draw_rect("示例试夹/" + side, (x, 150), (27, 11), "purple",\n'
                '                  z=52, width=1.5, fill=0.12, dashed=True, zone=False)')
    if name=="clear_rects":
        return ('arm.clear_rects(prefix="示例试夹/")  # 只清除示例试夹框\n'
                '# arm.clear_rects("目标区")  # 按完整名称清除一个矩形\n'
                '# arm.clear_rects()  # 清除全部矩形')
    if name in ("draw_cspace", "draw_cspace_points", "draw_cspace_path"):
        return _cspace_example(name, session)
    if name == "clear_cspace":
        return 'arm.clear_cspace("示例网格")\n# arm.clear_cspace()  # 清除全部自定义构型图层'
    if name=="read_input":
        return ('from pathlib import Path\nrelative = "data/肩轴试验.csv"\n'
                'if (Path(arm.project_dir()) / relative).is_file():\n'
                '    print(arm.read_input(relative).decode("utf-8-sig"))\n'
                'else:\n    print("请将 relative 改为本工程的数据文件路径")')
    if name in ("set_target","trajectory","preview_trajectory"):
        joint=next(((n,j) for n,j in session.joints().items() if j["target"] is not None),None)
        if joint is None:
            return ""
        n,j=joint
        lo,hi=j["minimum"],j["maximum"]
        goal=min(hi,max(lo,j["target"]+.06*(hi-lo)*(1 if j["target"]<=(lo+hi)/2 else -1)))
        unit="rad" if j["kind"]=="hinge" else "m"
        if name=="preview_trajectory":
            return (f"points = [(0.6, {{{n!r}: {goal:.9g}}})]  # {unit}\n"
                    'result = arm.preview_trajectory(points)\n'
                    'print(result["message"], "末端峰值误差 m", result["peak_tip_error"])\n'
                    'if result["ok"]:\n    print("试走通过，可提交这组路点")\n'
                    '    # arm.trajectory(points)')
        cmd=(f"arm.set_target({n!r}, {goal:.9g})  # {unit}\narm.wait(0.4)" if name=="set_target" else
             f"arm.trajectory([(0.6, {{{n!r}: {goal:.9g}}})])  # {unit}")
        return cmd+f"\nprint(arm.joints()[{n!r}]['value'])"
    if name=="plan_position":
        return 'xyz = arm.pose()["pos"]\nplan = arm.plan_position(xyz)\nprint(plan["ok"], plan["reason"])'
    if name=="plan_pose":
        return 'tip = arm.pose()\nplan = arm.plan_pose(tip["pos"], tip["quat"])\nprint(plan["ok"], plan["reason"], plan["error_m"], plan["error_rad"])'
    if name=="frames":
        tip="site:"+session.project.data["tip"]
        return f'snap = arm.frames()\nprint(snap.time, snap.names)\nprint(snap.pose({tip!r})["pos"])'
    if name=="capture_set":
        names=list(session.cameras())[:2]
        return f'group = arm.capture_set({names!r}, depth=True)\nprint(group["time"], list(group["frames"]))' if names else ""
    if name in ("capture","show_image","start_recording"):
        camera=next(iter(session.cameras()),None)
        if camera is None:
            return ""
        if name=="start_recording":
            return f"arm.start_recording({camera!r}, fps=10)\narm.wait(0.3)\nprint(arm.stop_recording())"
        get=f"frame = arm.capture({camera!r})"
        return get+('\narm.show_image("相机画面", frame["bgr"])' if name=="show_image" else '\nprint(frame["bgr"].shape)')
    if name=="stop_recording":
        return example("start_recording",session)
    if name=="wait":
        return 'arm.wait(0.2)\nprint(arm.state()["time"])'
    if name=="reset":
        axes=((n,j) for n,j in session.joints().items() if j["target"] is not None)
        fields=[]
        setup=""
        for angle,(n,j) in zip((30,60),axes):
            value=repr(j["target"])
            if j["kind"]=="hinge" and j["minimum"]<=radians(angle)<=j["maximum"]:
                setup="from math import radians\n"
                value=f"radians({angle})"
            fields.append(f"{n!r}: {value}")
        positions="{"+", ".join(fields)+"}" if fields else ""
        code=setup+"arm.reset("+positions+")\n"+'print(arm.state()["time"], arm.pose()["pos"])'
        item=next(_flat_blocks(session),None)
        if item is not None:
            x,y,_=item["pos"]
            yaw=degrees(item.get("euler",[0,0,0])[2])
            code+="\n# 指定方块世界坐标（毫米、度），请用下行替换上面的 reset"
            code+=f"\n# arm.reset(blocks={{{item['name']!r}: ({x*1000:.3f}, {y*1000:.3f}, {yaw:.3f})}})"
        return code
    if name in ("start","stop","pause","step"):
        return f'arm.{name}()\nprint(arm.state()["time"])'
    return f"print(arm.{name}())"
