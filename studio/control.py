"""统一的固定步长控制器。时间为仿真秒，关节采用 rad / m。"""
from bisect import bisect_right
from copy import deepcopy
from math import inf, isfinite, nextafter
from pathlib import Path
from time import time
from weakref import proxy

from .project import Project
from .robot import describe
from .planning import plan_position
from .simulation import Engine
from .motion_timing import fixed_steps, timed_segments, validate_limits
from .transmission import canonical_target
from .cspace_layers import CspaceAPI


class Session(CspaceAPI):
    def __init__(self, project, backend_factory=Engine, *, render=None):
        from .teach import TeachRecorder
        if render is not None and type(render) is not bool:
            raise ValueError("render 须为 True 或 False")
        self.project = project
        self.engine = backend_factory(project)
        if render is False and isinstance(self.engine,Engine):
            self.engine.render_enabled=False
        self.status = "paused"
        self.reset_generation = 0  # UI discontinuity marker, deliberately local to this session.
        self.cspace_layers = {}
        self.dt = float(project.data["timestep"])
        self.clock = self.engine.state()["time"]
        self._motion = None
        self._live_jog = None
        self._error = None
        self.command_timestamp = None
        self._last_issue = 0.
        self.checkpoint_origin = None
        self._signal_units = {}
        self.image_sink = None
        self.board_feed = None
        self._recording = None
        self._record_index = 0
        self.teach = TeachRecorder(self)

    @classmethod
    def load(cls, path, *, render=None):
        return cls(Project.open(Path(path)),render=render)

    def __enter__(self):
        return self

    def fork(self):
        return self._fork_as(Session)

    def _fork_as(self, session_type):
        project=Project(self.project.root,deepcopy(self.project.data))
        compiled=project
        if getattr(self.engine, "drive_config", None) is not None and self.engine.project is not self.project:
            # A restored checkpoint can become the live workspace. Keep the
            # temporary drive model separate from the project saved by Ctrl+S.
            compiled=Project(project.root,deepcopy(project.data))
            compiled.data["transmission"] = deepcopy(self.engine.drive_config)
        shadow=session_type(project,lambda _: self.engine.fork(compiled))
        shadow.clock,shadow.status,shadow._error=self.clock,self.status,self._error
        shadow.command_timestamp=self.command_timestamp
        shadow._last_issue=self._last_issue
        shadow.checkpoint_origin=deepcopy(self.checkpoint_origin)
        shadow._motion=deepcopy(self._motion)
        return shadow

    def __exit__(self, *_):
        self.close()

    def close(self):
        # 收尾过程中 self 仍持有现场。提前解除回指，示教写盘失败也能释放已关闭的模型。
        self.teach.session = proxy(self)
        self.board_feed = None
        try:
            try:
                self.end_live_jog()
                self.teach.stop("关闭仿真会话")
            finally:
                self.stop_recording()
        finally:
            self.engine.close()

    def state(self):
        feedback = self.engine.state()
        feedback.update(status=self.status, received_at=max(time(),self.command_timestamp or 0.),
                        command_timestamp=self.command_timestamp)
        if self._error:
            feedback["error"] = self._error
        return feedback

    def joints(self):
        return self.state()["joints"]

    def transmission(self, settings=None):
        """读取 V2 参数，或在复位后使用本会话参数。项目文件由常规界面保存。"""
        from .transmission import settings as validated
        current = self.engine.drive_config
        if current is None:
            raise ValueError("该试验适用于 V2 双轴裸臂，需原始 J1/J2 及其电机侧网格")
        if settings is None:
            return deepcopy(current)
        config = validated(settings, current)
        if self.teach.active or self.recording_reference():
            raise ValueError("请先结束示教或相机录像，再切换传动参数")
        if config != current:
            # Restoring an old direct-drive project must also restore its original
            # recording fingerprint, including the absence of any transmission key.
            project = self.project
            if config != validated(project.data.get("transmission", {})):
                project = Project(project.root, deepcopy(project.data))
                project.data["transmission"] = config
            candidate = Engine(project)
            candidate.render_enabled=self.engine.render_enabled
            # A running script may change only the selected profile, never reload a different robot.
            def assets(engine):
                return {name: raw for name, raw in engine._recording_files.items()
                        if name.startswith("source/") and name != "source/project.json"}
            if assets(candidate) != assets(self.engine):
                candidate.close()
                raise ValueError("磁盘机器人资源已变更，请先重开工程")
            old = self.engine
            candidate.viewport_rects = old.viewport_rects.copy()
            candidate.dead_zone = old.dead_zone
            self.engine = candidate
            old.close()
        self.reset()
        return deepcopy(config)

    def robot(self):
        return describe(self.project)

    def waypoint_model(self):
        from .waypoints import compiled_spec
        return compiled_spec(self)

    def configuration_segment(self,start,end,samples=81):
        """静态双轴构型直线与对应的世界端点。输入 rad、输出 m，无需 Qt 或渲染。"""
        from .configuration_space import ConfigurationSpace
        return ConfigurationSpace.from_session(self).line(start,end,samples=samples)

    def compare_paths(self, start, end, samples=81, *, names=None):
        """在调用时冻结现场，对照关节直线与端面直线，输入 rad，世界坐标为 m。"""
        from .headless import freeze
        from .path_correspondence import compare_paths
        return compare_paths(freeze(self, names), start, end, samples)

    def plan_position(self, xyz, duration=1.5, tolerance=.0005):
        return plan_position(self.engine, xyz, duration, tolerance)

    def preview_trajectory(self, points, limits=None, *, max_samples=0, settle_s=.35):
        """在当前现场的副本上按物理步试走，返回 SI 汇总及选定的显示帧。"""
        from .script_preview import check_options, summarize
        check_options(points, max_samples, settle_s)
        with self.fork() as shadow:
            return summarize(shadow, points, limits, max_samples, settle_s)

    def plan_pose(self, xyz, quat, duration=1.5, position_tolerance=.0005, angle_tolerance=.01):
        from .pose_ik import plan_pose
        return plan_pose(self, xyz, quat, duration, position_tolerance, angle_tolerance)

    def pose(self):
        return self.state()["tip"]

    def frames(self, names=None):
        """取同一仿真步的具名坐标系快照，点和方向可在快照上双向变换。"""
        return self.engine.frames(names)

    def _cspace(self, kind, name, *args):
        from .cspace_layers import update
        return update(self, kind, name, *args)

    def _project_cspace(self):
        # 保留脚本输入的格点，重投影已改动的矩形或限位。上次脚本拿到的名单仍是快照。
        for name, layer in self.cspace_layers.items():
            if layer.kind == "grid":
                self.cspace_layers[name] = layer.project(self.engine)

    def set_dead_zone(self, radius=0, *, center=None, j1=None, j2=None, j3=None):
        """替换本会话的平面末端禁入圆（mm）和前三根主动转轴的规划范围（度）。"""
        from .dead_zone import DeadZone
        from .planar_motion import PlanarArm
        arm = PlanarArm(self.engine, constrained=False)
        zone = DeadZone.make(arm, radius, center=center, j1=j1, j2=j2, j3=j3)
        self._replace_dead_zone(zone)
        return zone.as_dict()

    def get_dead_zone(self):
        """读取当前会话的有效死区。未设置或清除后返回 None。"""
        zone = self.engine.dead_zone
        return zone.as_dict() if zone is not None else None

    def clear_dead_zone(self):
        """移除自定义死区，恢复模型的角度范围。"""
        self._replace_dead_zone(None)

    def _replace_dead_zone(self, zone):
        if self.engine.dead_zone != zone:
            self.engine.dead_zone = zone
            self.engine.rect_revision += 1
            self._project_cspace()

    def draw_rect(self, name, center, size, color="white", *, angle=0, z=0, fill=0.0, width=2.0,
                  dashed=False, zone=True):
        """在世界 XY 平面画框（毫米、度）。dashed 切换虚线，zone=False 只标注三维视图。"""
        from .viewport_rects import Rect, rect_name
        name = rect_name(name)
        rect = Rect.make(center, size, color, angle, z, fill, width, dashed=dashed, zone=zone)
        engine = self.engine
        previous = engine.viewport_rects.get(name)
        if previous != rect:
            engine.viewport_rects[name] = rect
            engine.rect_revision += 1
            if rect.zone or (previous is not None and previous.zone):
                self._project_cspace()

    def clear_rects(self, name=None, *, prefix=None):
        """按名称或非空前缀移除矩形，省略两者时清空本次会话所有矩形。"""
        from .viewport_rects import rect_name
        engine = self.engine
        rects = engine.viewport_rects
        if prefix is not None:
            if name is not None:
                raise ValueError("name 和 prefix 只能指定一个")
            if not isinstance(prefix, str) or not prefix.strip():
                raise ValueError("prefix 必须是非空字符串")
            keys = [key for key in rects if key.startswith(prefix)]
        elif name is not None:
            keys = [name] if rect_name(name) in rects else []
        else:
            keys = list(rects)
        if not keys:
            return
        reproject = any(rects[key].zone for key in keys)
        for key in keys:
            del rects[key]
        engine.rect_revision += 1
        if reproject:
            self._project_cspace()

    def contacts(self):
        return self.state()["contacts"]

    def cameras(self):
        return self.engine.cameras()

    def sensors(self):
        return self.engine.sensors()

    def measure(self,name,value,unit=""):
        from .experiment_signals import measurement
        name,value,unit=measurement(name,value,unit)
        established=self._signal_units.setdefault(name,unit)
        if established!=unit:
            raise ValueError(f"{name} 在该段已使用单位 {established!r}")
        return dict(name=name,value=value,unit=unit,time=self.clock)

    def mark(self,name):
        from .experiment_signals import label
        return dict(name=label(name),time=self.clock)

    def board_encoders(self, record=False):
        from .board_feedback import unbound
        if type(record) is not bool:
            raise ValueError("record 必须为 True 或 False")
        return self.board_feed.snapshot() if self.board_feed is not None else unbound()

    def capture(self, name="overhead", depth=False):
        frame = self.engine.capture(name, depth=depth)
        # Read on the same simulation step, including each encoder's acquisition time.
        frame["sensors"] = self.sensors()
        feedback = self.engine.state()
        frame.update({key:feedback[key] for key in ("joints","contacts","tip","error")})
        return frame

    def capture_set(self, names=None, depth=False, frames=None):
        # Physics and RPC share one owning thread. Read joint/sensor feedback once, then render
        # each view from the independent MjData copied by the backend.
        state = self.engine.state()
        sensors = self.sensors()
        poses = self.frames(frames) if frames is not None else None
        images = self.engine.capture_set(names,depth)
        if any(f["time"] != state["time"] for f in images.values()) or (poses is not None and poses.time!=state["time"]):
            raise RuntimeError("采集与关节反馈未处于同一物理步")
        group = dict(time=state["time"],frames=images,sensors=sensors,
                     **{k:state[k] for k in ("joints","contacts","tip","objects","error")})
        if poses is not None:
            group["poses"] = poses
        return group

    def start_recording(self, name="overhead", fps=15, depth=False):
        """按仿真时钟采样，轨迹执行期间也记录。返回当前项目里的录像目录。"""
        if not getattr(self.engine,"render_enabled",True):
            raise RuntimeError("本次使用无渲染模式，不能启动相机录像")
        from .vision import Recording
        if self._recording is not None:
            raise RuntimeError("已有进行中的脚本采集")
        if not 0 < fps <= min(240, 1/self.dt):
            raise ValueError("录像频率必须为正且不超过物理步频及 240 Hz")
        frame = self.capture(name,depth)
        writer = Recording.create(self.project.root/"runs/recordings",fps)
        try:
            writer.append(frame,frame["sensors"])
        except Exception:
            writer.close()
            raise
        self._record_index = 1
        self._recording = (writer, name, bool(depth), self.clock)
        return str(writer.path)

    def stop_recording(self):
        if self._recording is not None:
            writer = self._recording[0]
            self._recording = None
            writer.close()
            return {"path":str(writer.path),"frames":writer.count}

    def recording_reference(self):
        if self._recording is not None:
            writer = self._recording[0]
            index = (writer.path/"frames.jsonl").relative_to(self.project.root/"runs")
            return dict(recording_id=writer.identifier, index=index.as_posix())

    def project_dir(self):
        return str(self.project.root)

    def read_input(self,relative_path):
        from .run_inputs import model_paths,read_local
        return read_local(self.project.root,relative_path,model_paths(self.engine))[1]

    def show_image(self, title, bgr):
        from .vision import bgr_image, save_image
        image = bgr_image(bgr)
        if self.image_sink is not None:
            self.image_sink(str(title), image)
        else:
            # Keep the most recent headless preview at a predictable, project-local path.
            path = self.project.root / "runs/images/last-preview.png"
            save_image(path, image)
            return str(path)

    @property
    def trajectory_active(self):
        return self._motion is not None

    def _mark_command(self):
        # Windows can give several commands the same wall time. Existing UI owners
        # compare this Unix-seconds field, so give each accepted command a distinct
        # value, even across a reset (public stamp cleared) or a restored snapshot.
        previous = max(self._last_issue,self.command_timestamp or 0.)
        stamp = time()
        if stamp <= previous:
            following = nextafter(previous,inf)
            if isfinite(following):
                stamp = following
        self._last_issue = self.command_timestamp = stamp

    def set_target(self, name, value):
        self.engine.set_target(name, value)
        self._motion = None
        self._mark_command()
        if self.teach.active:
            self.teach.target(name, canonical_target(self.engine, name, float(value)))

    def begin_live_jog(self, path, rates, model, lead):
        from .gamepad_input import ScriptJog
        if self._live_jog is not None:
            raise ValueError("实时点动正在运行")
        self._live_jog = ScriptJog(self,path,rates,model,lead)
        return False  # A direct Session needs explicit integration between input samples.

    def update_live_jog(self, sample, source, note):
        if self._live_jog is None:
            raise ValueError("实时点动已结束")
        return self._live_jog.update(self,sample,source,note)

    def end_live_jog(self):
        jog,self._live_jog = self._live_jog,None
        if jog is not None:
            jog.close(self)

    def start(self):
        if self.status == "error":
            raise RuntimeError("请先重置仿真以清除错误")
        self.status = "running"

    def pause(self):
        if self.status != "error":
            self.status = "paused"

    def stop(self):
        self.end_live_jog()
        self.teach.stop("仿真停止")
        self.stop_recording()
        self._motion = None
        if self.status != "error":
            self.status = "stopped"

    def reset(self, positions=None, *, blocks=None):
        """从零时刻开始，可覆盖关节位置（rad 或 m）及方块平面位姿（x mm, y mm, 角度 °）。"""
        if positions is not None and not isinstance(positions, dict):
            raise ValueError("reset 的 positions 应为关节名到初始位置的字典")
        if blocks is not None and not isinstance(blocks, dict):
            raise ValueError("reset 的 blocks 应为方块名到 (x 毫米, y 毫米, 角度) 的字典")
        # 校验失败时也要保留正在运行的轨迹、手柄、录像和示教。
        if blocks:
            initial = self.engine.prepare_reset(positions or {}, blocks=blocks)
        else:
            initial = self.engine.prepare_reset(positions) if positions else None
        self.end_live_jog()
        self.teach.stop("仿真复位")
        self.stop_recording()
        if initial is None:
            self.engine.reset()
        else:
            self.engine.reset(initial_qpos=initial)
        self.reset_generation += 1
        self._motion = None
        self._error = None
        self.clock = self.engine.state()["time"]
        self.command_timestamp = None
        self.checkpoint_origin = None
        self.status = "paused"
        self._signal_units.clear()

    def schedule(self, points, limits=None):
        """提交 [(相对秒, {关节: 目标}), ...]。全部校验后才生效。"""
        state = self.joints()
        previous = {k: v["target"] for k, v in state.items()}
        times = [0.0]
        poses = [previous.copy()]
        driven = set()
        for second, goals in points:
            second = float(second)
            if not isfinite(second) or second <= times[-1] or not goals:
                raise ValueError("路点时间必须为严格递增的正数，目标不能为空")
            for key, raw in goals.items():
                if key not in state or state[key]["target"] is None:
                    raise ValueError(f"没有可控制的关节 {key}")
                joint = state[key]
                value = canonical_target(self.engine, key, float(raw))
                if not isfinite(value) or not joint["minimum"] <= value <= joint["maximum"]:
                    raise ValueError(f"{key} 的目标 {value} 超出限位")
                previous[key] = value
                driven.add(key)
            times.append(second)
            poses.append(previous.copy())
        if not driven:
            raise ValueError("轨迹至少需要一个路点")
        if limits is not None:
            validate_limits(limits,{n for n,j in state.items() if j["target"] is not None})
            if limits:
                times = [0.,*(s["end"] for s in timed_segments(times,poses,limits,self.dt))]
        fixed_steps(times[-1], self.dt)  # Reject an unrepresentable duration before taking control.
        self._motion = (self.clock, times, poses, sorted(driven))
        self._mark_command()
        return self.clock + times[-1]

    def _apply_motion(self):
        if self._motion is None:
            return
        start, times, poses, keys = self._motion
        # A run can start at a nonzero clock. Compare fixed steps, since adding
        # dt to a float for thousands of steps can leave the last command pending.
        tick = round((self.clock - start) / self.dt) + 1
        elapsed = tick * self.dt
        i = min(bisect_right(times, elapsed), len(times) - 1)
        if tick >= fixed_steps(times[i], self.dt):
            elapsed = times[i]
        t = (elapsed - times[i - 1]) / (times[i] - times[i - 1])
        blend = t*t*(3 - 2*t)
        for key in keys:
            first, last = poses[i-1][key], poses[i][key]
            value = first + blend*(last-first) if t < 1 else last
            self.engine.set_target(key, value)
            if self.teach.active:
                self.teach.target(key, value)
        if elapsed >= times[-1]:
            self._motion = None

    def step(self):
        if self.status == "error":
            raise RuntimeError(self._error or "请重置仿真")
        try:
            self._apply_motion()
            self.engine.step()
            self.clock += self.dt
            if self.teach.active:
                self.teach.step()
            if self._recording is not None:
                writer, name, depth, start = self._recording
                if (self.clock-start)*writer.fps + 1e-9 >= self._record_index:
                    frame = self.capture(name,depth)
                    writer.append(frame,frame["sensors"])
                    self._record_index += 1
        except Exception as exc:
            self.status = "error"
            self._error = str(exc)
            raise

    def advance(self, n=1):
        if self.status == "running":
            for _ in range(n):
                self.step()

    def wait(self, seconds):
        """无界面同步推进。桌面脚本代理在相同仿真时钟上等待。"""
        seconds = float(seconds)
        if not isfinite(seconds) or seconds < 0:
            raise ValueError("等待时间必须为有限非负秒数")
        ticks = fixed_steps(seconds, self.dt)
        self.start()
        self.advance(ticks)

    def trajectory(self, points, limits=None):
        self.schedule(points,limits)
        self.wait(self._motion[1][-1])
