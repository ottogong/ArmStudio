"""可信本地 Python 程序在独立进程执行，通过请求/应答访问窗口中的控制器。"""
import contextlib
from datetime import datetime
import io
import math
import operator
import os
from multiprocessing import get_context, parent_process
from pathlib import Path
import runpy
import sys
import traceback
from threading import RLock, Thread
from time import monotonic

from .motion_replay import start_metadata
from .hardware.api import Robot, RobotEndpoint
from .hardware.service import HardwareService
from .motion_timing import fixed_steps
from .script_cspace import ConfigurationJob, TRANSFER, read_rows
from .cspace_layers import CspaceAPI
from .script_output import OutputWriter, write_batch
from .teach import _play_steps, _reset_for_playback, sample_fields
from .record_metadata import metadata, write_event


class _WorkerChannel:
    def __init__(self,connection):
        self.connection=connection
        self._send_lock=RLock()
        self._reply_lock=RLock()

    def send(self,message):
        with self._send_lock:
            self.connection.send(message)

    def request(self,message, *, watch=None):
        with self._reply_lock:
            self.send(message)
            reply = self.connection.recv()
            # Keep the request lock throughout a pause, including watch updates.
            # A background arm call cannot consume the debugger's resume command.
            while watch is not None and reply[0] == "debug_watch":
                _, index, sources = reply
                self.send(("debug_values", watch(index, sources)))
                reply = self.connection.recv()
            return reply

    def close(self):
        self.connection.close()


class _RemoteArm(CspaceAPI):
    def __init__(self, pipe):
        self.pipe = pipe

    def _call(self, op, *args):
        ok, value = self.pipe.request(("call", op, args))
        if not ok:
            raise ValueError(value)
        return value

    def _cspace(self, kind, name, *args):
        return self._call("_cspace", kind, name, *args)

    def state(self): return self._call("state")
    def robot(self): return self._call("robot")
    def waypoint_model(self): return self._call("waypoint_model")
    def configuration_segment(self,start,end,samples=81):
        return self._configuration_query("configuration_segment", start, end, samples)
    def compare_paths(self, start, end, samples=81, *, names=None):
        return self._configuration_query("compare_paths", start, end, samples, names)
    def _configuration_query(self, name, *args):
        # 领取期间仍持有同一应答槽；脚本内的其他线程不会在确认前误领下一条应答。
        with self.pipe._reply_lock:
            receipt = self._call(name, *args)
            if TRANSFER not in receipt:
                return receipt
            try:
                return read_rows(receipt)
            finally:
                self._call("_configuration_received",receipt[TRANSFER])
    def plan_position(self, xyz, duration=1.5, tolerance=.0005):
        return self._call("plan_position", xyz, duration, tolerance)
    def preview_trajectory(self, points, limits=None, *, max_samples=0, settle_s=.35):
        return self._call("preview_trajectory", points, limits, max_samples, settle_s)
    def plan_pose(self, xyz, quat, duration=1.5, position_tolerance=.0005, angle_tolerance=.01):
        return self._call("plan_pose", xyz, quat, duration, position_tolerance, angle_tolerance)
    def joints(self): return self._call("joints")
    def transmission(self, settings=None): return self._call("transmission", settings)
    def contacts(self): return self._call("contacts")
    def cameras(self): return self._call("cameras")
    def sensors(self): return self._call("sensors")
    def measure(self,name,value,unit=""): return self._call("measure",name,value,unit)
    def mark(self,name): return self._call("mark",name)
    def board_encoders(self, record=False): return self._call("board_encoders", record)
    def start_recording(self, name="overhead", fps=15, depth=False):
        return self._call("start_recording",name,fps,depth)
    def stop_recording(self): return self._call("stop_recording")
    def capture(self, name="overhead", depth=False): return self._call("capture", name, depth)
    def capture_set(self, names=None, depth=False, frames=None): return self._call("capture_set", names, depth, frames)
    def project_dir(self): return self._call("project_dir")
    def read_input(self,relative_path): return self._call("read_input", relative_path)
    def show_image(self, title, bgr): return self._call("show_image", title, bgr)
    def pose(self): return self._call("pose")
    def frames(self, names=None): return self._call("frames", names)
    def set_dead_zone(self, radius=0, *, center=None, j1=None, j2=None, j3=None):
        return self._call("set_dead_zone", radius, center, j1, j2, j3)
    def get_dead_zone(self): return self._call("get_dead_zone")
    def clear_dead_zone(self): return self._call("clear_dead_zone")
    def draw_rect(self, name, center, size, color="white", *, angle=0, z=0, fill=0.0, width=2.0,
                  dashed=False, zone=True):
        return self._call("draw_rect", name, center, size, color, angle, z, fill, width, dashed, zone)
    def clear_rects(self, name=None, *, prefix=None): return self._call("clear_rects", name, prefix)
    def set_target(self, name, value): return self._call("set_target", name, value)
    def begin_live_jog(self, path, rates, model, lead):
        self._call("begin_live_jog", path, rates, model, lead)
        self.start()  # Both desktop clocks and the recorded CLI can advance between input samples.
        return True
    def update_live_jog(self, sample, source, note): return self._call("update_live_jog", sample, source, note)
    def end_live_jog(self): return self._call("end_live_jog")
    def trajectory(self, points, limits=None): return self._call("trajectory", list(points), limits)
    def wait(self, seconds): return self._call("wait", seconds)
    def start(self): return self._call("start")
    def pause(self): return self._call("pause")
    def stop(self): return self._call("stop")
    def reset(self, positions=None, *, blocks=None):
        if blocks is not None:
            return self._call("reset", positions, blocks)
        return self._call("reset") if positions is None else self._call("reset", positions)
    def step(self): return self._call("step")


class _ScriptInput(io.TextIOBase):
    """子进程中的文本输入。专用管道使阻塞读取不会占用仿真 RPC。"""

    encoding = "utf-8"

    def __init__(self, pipe, output):
        self.pipe = pipe
        self.output = output
        self.buffered = ""
        self.eof = False
        self.lock = RLock()

    def readable(self):
        return True

    def readline(self, size=-1):
        size = operator.index(size) if size is not None else -1
        with self.lock:
            if self.closed:
                raise ValueError("I/O operation on closed file")
            if size == 0:
                return ""
            if not self.buffered and not self.eof:
                self.output.flush()
                self.pipe.send(self.output.last_fragment[-200:])
                self.output.last_fragment = ""
                line = self.pipe.recv()
                if line is None:
                    self.eof = True
                else:
                    self.buffered = line + "\n"
            n = len(self.buffered) if size < 0 else size
            result, self.buffered = self.buffered[:n], self.buffered[n:]
            return result

    def read(self, size=-1):
        size = operator.index(size) if size is not None else -1
        with self.lock:
            if self.closed:
                raise ValueError("I/O operation on closed file")
            parts = []
            while size != 0:
                part = self.readline(size)
                if not part:
                    break
                parts.append(part)
                if size > 0:
                    size -= len(part)
            return "".join(parts)


def execute_script(filename, arm, project_root, *, robot=None):
    """Run a project file with normal Python script semantics in GUI and CLI alike."""
    filename = Path(filename).resolve(strict=True)
    previous_path, previous_args = sys.path[:], sys.argv
    previous_dir = Path.cwd()
    try:
        os.chdir(project_root)
        sys.path[:0] = [str(filename.parent), str(project_root)]
        sys.argv = [str(filename)]
        try:
            if robot is None:
                robot = Robot(RobotEndpoint(HardwareService()).request)
            runpy.run_path(str(filename), init_globals={"arm": arm, "robot": robot}, run_name="__main__")
        except SystemExit as exc:
            if exc.code is not None and exc.code != 0:
                raise
    finally:
        sys.path[:] = previous_path
        sys.argv = previous_args
        os.chdir(previous_dir)


def _exit_with_owner(owner):
    owner.join()  # Wait for the original process handle/sentinel, without polling a PID.
    os._exit(1)


def _worker(pipe, filename, project_root, breakpoints, input_pipe):
    # User code must not begin before the host has established lifetime ownership.
    try:
        native_job = pipe.recv()
    except (EOFError,OSError):
        input_pipe.close()
        pipe.close()
        return
    if not native_job:
        Thread(target=_exit_with_owner,args=(parent_process(),),name="ArmStudio script owner",daemon=True).start()
    pipe=_WorkerChannel(pipe)
    # Trusted scripts share the host service. Disallow accidental physical pySerial opens
    # in this process, while leaving software loop:// tests available.
    try:
        import serial
    except ModuleNotFoundError:
        pass  # The compute-only runtime has no pySerial.
    else:
        def reject_open(_):
            raise serial.SerialException("F5 子进程不能打开物理串口，请使用 robot 或共享板载反馈")
        serial.Serial.open = reject_open
    from .script_errors import FailureSources
    from .run_sources import ExecutedSources
    sources = FailureSources(project_root)
    sys.addaudithook(sources.audit)
    def publish_source(path,kind,raw,reason):
        relative=Path(path).relative_to(sources.root).as_posix()
        pipe.send(("script_source",relative,kind,raw,reason))
    executed=ExecutedSources(sources.local,publish_source)
    sys.addaudithook(executed.audit)
    stream = OutputWriter(pipe,"stdout")
    errors = OutputWriter(pipe,"stderr",stream.lock)
    previous_stdin = sys.stdin
    sys.stdin = _ScriptInput(input_pipe, stream)
    try:
        trace = contextlib.nullcontext()
        if breakpoints:
            from .script_debug import ScriptTrace
            trace = ScriptTrace(pipe, filename, breakpoints, project_root)
        with contextlib.redirect_stdout(stream), contextlib.redirect_stderr(errors), trace:
            arm = _RemoteArm(pipe)
            execute_script(filename, arm, project_root,
                           robot=Robot(lambda op, params: arm._call("_robot", op, params)))
        stream.flush()
        errors.flush()
        pipe.send(("done",))
    except BaseException as exc:
        stream.flush()
        errors.flush()
        message = traceback.format_exc()
        try:
            executed.syntax_error(exc)
            report = sources.report(exc)
        except Exception:
            report = dict(frames=[], sources={})
        pipe.send(("failure", message, report))
    finally:
        sys.stdin = previous_stdin
        input_pipe.close()
        pipe.close()


class ScriptRunner:
    def __init__(self, session, log, input_changed=None, log_batch=None, *, hardware=None):
        self.session, self.log = session, log
        self.hardware = hardware or HardwareService()
        self._device = None
        self._in_device_call = False
        self.log_batch = log_batch
        self.process = self.pipe = self.record = None
        self._worker_job = None
        self.until = None
        self._wait_start, self._wait_ticks = 0., 0
        self.next_sample = 0.0
        self.last_record = None
        self.last_failure = None
        self.last_result = None
        self.debugging = False
        self.debug_pause = None
        self._resume_clock = False
        self.debug_entry = None
        self.debug_sources = {}
        self._watch_sent = None
        self._resume_after_watch = None
        self.command_clock = False
        self.free_running = False
        self.observed_at = {}
        self.input_changed = input_changed
        self.input_pipe = None
        self.input_request = None
        self._input_sequence = 0
        self.file_job = None
        self.preview_job = None

    @property
    def active(self):
        return self.process is not None

    def _event(self, event, **fields):
        if self.record:
            write_event(self.record, self.session.clock, event, **fields)

    def start(self, path, breakpoints=(), *, command_clock=False, device_control=False, confirm=None):
        if self.active:
            raise RuntimeError("请先结束当前脚本")
        source = Path(path).resolve(strict=True)
        self.last_failure = None
        self.last_result = None
        self.command_clock = command_clock
        self._last_pose_time = self._last_measurement_time = None
        self._last_board_observation = None
        self.free_running = False
        self.observed_at.clear()
        if breakpoints:
            from .script_debug import breakpoint_map
            breakpoints = breakpoint_map(breakpoints,source,self.session.project.root)
        folder = self.session.project.root / "runs"
        folder.mkdir(exist_ok=True)
        self.last_record = folder / (datetime.now().strftime("%Y%m%d-%H%M%S-%f") + ".jsonl")
        ctx = get_context("spawn")
        self.pipe, child = ctx.Pipe()
        self.input_pipe, input_child = ctx.Pipe()
        try:
            if device_control and not source.is_relative_to(self.session.project.root.resolve()):
                raise ValueError("仅可授权当前工程中的脚本")
            grant = self.hardware.claim_script() if device_control else None
            self._device = RobotEndpoint(self.hardware, grant, confirm)
            self.record = self.last_record.open("x", encoding="utf-8")
            from .run_inputs import InputLedger, SCHEMA
            self.input_ledger = InputLedger(self.session,self.last_record)
            origin = {"checkpoint":self.session.checkpoint_origin} if self.session.checkpoint_origin else {}
            model=start_metadata(self.session.engine,self.last_record)
            from .runtime_info import current as runtime_versions
            if model:
                from .checkpoint import record_start
                origin["initial_state"]=record_start(self.session,self.last_record)
                info=self.session.project.data
                origin["project_info"]={k:info[k] for k in ("name","physics_source","coordinates") if k in info}
                if source.is_relative_to(self.session.project.root):
                    origin["entry_script"]=source.relative_to(self.session.project.root).as_posix()
            self._event("start", script=source.name, input_schema=SCHEMA, script_clock="command" if command_clock else "realtime",
                        runtime=runtime_versions(), metadata=metadata("script", project=self.session.project),
                        **origin, **model)
            self.debugging = bool(breakpoints)
            self.debug_entry = source
            self.debug_sources.clear()
            args = child, str(source), self.session.project.root, breakpoints, input_child
            self.process = ctx.Process(target=_worker, args=args, daemon=True)
            self.process.start()
            if os.name == "nt":
                from .script_process import WindowsWorkerJob
                try:
                    self._worker_job = WindowsWorkerJob(self.process)
                except OSError as exc:
                    if exc.winerror != 5:  # A restricted outer Windows job can prohibit nested assignment.
                        raise
                    self._event("worker_lifetime",method="parent_sentinel",reason=str(exc))
                    self.log("外层作业限制 Windows 进程绑定，脚本将通过等待线程检测宿主退出")
            elif sys.platform == "linux":
                import errno
                from .linux_script_guard import LinuxWorkerGuard
                try:
                    self._worker_job = LinuxWorkerGuard(self.process)
                except OSError as exc:
                    if exc.errno not in (errno.ENOSYS, errno.EPERM, errno.EACCES):
                        raise
                    self._event("worker_lifetime", method="parent_sentinel", reason=str(exc))
                    self.log("Linux 未提供可用 pidfd，宿主关闭后须等脚本释放 Python 解释器锁才能自动结束")
            self.pipe.send(self._worker_job is not None)
            if grant is not None:
                from multiprocessing.connection import wait
                sentinel = self.process.sentinel
                def watch_exit():
                    try:
                        wait([sentinel])
                    except (OSError, ValueError):
                        pass
                    finally:
                        self.hardware.end_script(grant)
                Thread(target=watch_exit, name="ArmStudio robot script", daemon=True).start()
            self.session._signal_units.clear()
            self.session.start()
        except BaseException:
            self._finish("启动失败", True)
            raise
        finally:
            child.close()
            input_child.close()
        self.next_sample = self.session.clock
        self.log("运行 " + source.name)

    def send_input(self, token, line):
        """为当前请求提交一行；None 表示 EOF。旧窗口的迟到提交会被忽略。"""
        if self.input_request is None or self.input_request[0] != token:
            return False
        try:
            self.input_pipe.send(line)
        except (EOFError, OSError) as exc:
            self._finish(f"标准输入连接已关闭 · {exc}", True)
            return False
        self.input_request = None
        self.input_changed()
        return True

    def _check_input(self):
        if self.input_request is not None or self.input_pipe is None:
            return
        try:
            if not self.input_pipe.poll():
                return
            prompt = self.input_pipe.recv()
        except (EOFError, BrokenPipeError):
            # Windows 的 poll 在子进程退出时也会报告 ERROR_BROKEN_PIPE。
            # 正常完成与异常信息随后仍从原来的控制管道读取。
            self.input_pipe.close()
            self.input_pipe = None
            return
        if self.input_changed is None:
            self._finish("后台运行没有标准输入界面，请在桌面运行此脚本并输入数据", True)
            return
        self._input_sequence += 1
        self.input_request = self._input_sequence, prompt
        self.input_changed()

    def watch_debug(self, index, sources):
        """Asynchronous and coalescing. Only the current pause owns these values."""
        info = self.debug_pause
        if info is None or type(index) is not int or not 0 <= index < len(info["stack"]):
            raise ValueError("请选择已暂停的调试栈帧")
        from .debug_expressions import validate_watches
        request = index, validate_watches(sources)
        info["watch_request"] = request
        info.pop("watch_results", None)
        if self._watch_sent is None and request[1]:
            try:
                self.pipe.send(("debug_watch", *request))
                self._watch_sent = request
            except (EOFError, OSError, RuntimeError) as exc:
                self._finish(f"读取监视变量失败 {exc}", True)
                raise

    def resume_debug(self, mode="continue", breakpoints=None):
        if self.debug_pause is None:
            raise RuntimeError("脚本当前没有停在断点")
        if mode not in ("continue", "next", "into", "out"):
            raise ValueError("无效的调试恢复模式")
        if breakpoints is not None:
            from .script_debug import breakpoint_map
            breakpoints = breakpoint_map(breakpoints,self.debug_entry,self.session.project.root)
        info = self.debug_pause
        try:
            message = ("debug_resume", mode, breakpoints)
            if self._watch_sent is not None:
                # Read the reply first. Two simultaneous large writes (watch values,
                # breakpoint map) can otherwise fill both ends of a duplex pipe.
                self._resume_after_watch = message
            else:
                self.pipe.send(message)
            if self._resume_clock:
                self.session.start()
            self._event("debug_resume", file=info["file"], line=info["line"], mode=mode)
        except (EOFError, OSError, RuntimeError) as exc:
            self._finish(f"调试恢复失败 {exc}", True)
            raise
        self.debug_pause = None
        self._watch_sent = None
        self._resume_clock = False

    def _sample(self):
        self._event("sample", **sample_fields(self.session))
        self._last_pose_time = self.session.clock
        self.next_sample = self.session.clock + 0.05

    def _sample_due(self):
        if self.record and self.session.clock >= self.next_sample:
            self._sample()

    def advance_clock(self, steps):
        """桌面与参数扫描共用同一时钟。等待结束的下一条命令由 poll 派发。"""
        if self.session.status != "running" or self.debug_pause is not None or self.preview_job is not None:
            return
        if not (self.active and self.command_clock):
            self.session.advance(steps)
            return
        if self.until is not None:
            steps = min(steps, self._remaining_ticks())
        elif not self.free_running:
            return
        for _ in range(steps):
            self.session.step()
            self._sample_due()

    def _remaining_ticks(self):
        # Also counts manual single-steps taken while the script was paused.
        return max(0, self._wait_ticks - round((self.session.clock-self._wait_start)/self.session.dt))

    def _dispatch(self, name, args):
        if name == "_robot":
            self._in_device_call = True
            pipe, endpoint = self.pipe, self._device
            try:
                reply = (True, endpoint.request(*args))
            except (ValueError, KeyError, TypeError, RuntimeError) as exc:
                reply = (False, str(exc))
            finally:
                self._in_device_call = False
            if pipe is self.pipe and endpoint is self._device:
                pipe.send(reply)
            return
        if name == "_configuration_received":
            job = self.preview_job
            if not isinstance(job,ConfigurationJob) or not job.awaiting_receipt or args != (str(job.path),):
                raise ValueError("构型结果领取凭证已失效")
            self.preview_job = None
            job.discard()
            if job.origin != job.state_key(self.session):
                raise ValueError(job.stale_message)
            self.observed_at.clear()
            self.pipe.send((True,None))
            return
        if name in ("configuration_segment", "compare_paths"):
            job = ConfigurationJob(self.session, *args, comparison=name == "compare_paths")
            job.start()
            self.preview_job=job
            return
        if name == "preview_trajectory":
            from .script_preview import PreviewJob
            job = PreviewJob(self.session, *args)
            try:
                job.start()
            except RuntimeError:
                job.shadow.close()
                raise
            self.preview_job = job
            return
        if name=="read_input":
            from .run_inputs import InputJob
            self.file_job=InputJob(self.input_ledger,*args)
            self.file_job.start()
            return
        if name == "board_encoders":
            record, = args
            if type(record) is not bool:
                raise ValueError("record 必须为 True 或 False")
            result = self.session.board_encoders()
            mark = tuple(result[k] for k in ("connection_id","segment","seq","status","revision"))
            if record and mark != self._last_board_observation:
                self._event("board_encoders", observation=result)
                self._last_board_observation = mark
            self.pipe.send((True,result))
            return
        if name == "_cspace":
            self.pipe.send((True, self.session._cspace(*args)))
            return
        if name == "set_dead_zone":
            radius, center, j1, j2, j3 = args
            zone = self.session.set_dead_zone(radius, center=center, j1=j1, j2=j2, j3=j3)
            self.pipe.send((True, zone))
            return
        if name == "draw_rect":
            key, center, size, color, angle, z, fill, width, dashed, zone = args
            self.session.draw_rect(key, center, size, color, angle=angle, z=z, fill=fill, width=width,
                                   dashed=dashed, zone=zone)
            self.pipe.send((True, None))
            return
        if name == "clear_rects":
            key, prefix = args
            self.session.clear_rects(key, prefix=prefix)
            self.pipe.send((True, None))
            return
        change_profile = name == "transmission" and args[0] is not None
        reset=name in {"reset","teach_reset"} or change_profile
        pending_measurement=(self._last_measurement_time is not None and
                             (self._last_pose_time is None or self._last_measurement_time>self._last_pose_time))
        if (reset and pending_measurement or change_profile and self._last_pose_time != self.session.clock or
                name in {"stop_recording","reset","teach_reset","stop"} and self.session.recording_reference()):
            self._sample()
        if reset:
            self._last_pose_time = self._last_measurement_time = None
        if self.command_clock and name in {"state", "joints", "pose", "contacts", "sensors"}:
            if (not self.free_running and self.session.status == "running"
                    and self.observed_at.get(name) == self.session.clock):
                self.session.step()
                self._sample_due()
            self.observed_at[name] = self.session.clock
        if name == "transmission":
            result = self.session.transmission(*args)
            if change_profile:
                self._event("reset", transmission=result)
                self._sample()
            self.pipe.send((True, result))
        elif name in {"teach_reset", "teach_steps"}:
            if name == "teach_reset":
                _reset_for_playback(self.session, *args)
                self.next_sample = self.session.clock + self.session.dt
                self._event("reset")
            else:
                _play_steps(self.session, *args)
            self.pipe.send((True, None))
        elif name in {"measure","mark"}:
            result=getattr(self.session,name)(*args)
            if name=="mark" and self._last_pose_time!=self.session.clock:
                self._sample()
            elif name=="measure":
                self._last_measurement_time=self.session.clock
            self._event("measurement" if name=="measure" else "marker",**result)
            self.pipe.send((True,result))
        elif name in {"trajectory", "wait"}:
            if name == "trajectory":
                self.session.schedule(*args)
                seconds = self.session._motion[1][-1]
            else:
                seconds = float(args[0])
                if not math.isfinite(seconds) or seconds < 0:
                    raise ValueError("等待时间必须为有限非负秒数")
            self._wait_ticks = fixed_steps(seconds, self.session.dt)
            self._wait_start = self.session.clock
            self.until = self._wait_start + seconds
            self.session.start()
        elif name in {"state","robot","waypoint_model","plan_position","plan_pose","joints","contacts","pose","frames","set_target","begin_live_jog","update_live_jog","end_live_jog","reset","pause","stop","start","step",
                      "capture","capture_set","cameras","sensors","show_image","project_dir","start_recording","stop_recording",
                      "get_dead_zone","clear_dead_zone"}:
            if name == "reset" and len(args) == 2:
                result = self.session.reset(args[0], blocks=args[1])
            else:
                result = getattr(self.session, name)(*args)
            if name == "start_recording":
                self._sample()
                self._event("camera_recording", **self.session.recording_reference())
            self.pipe.send((True, result))
            if name == "reset":
                self.next_sample = self.session.clock + self.session.dt
                self._event("reset")
                if any(args):
                    self._sample()  # 保留自定义关节和方块起姿，即使下一条语句立即开始运动。
        else:
            raise ValueError(f"无此 API 方法 {name}")
        if self.command_clock:
            if name == "start":
                self.free_running = True
            elif reset or name in {"stop", "pause"}:
                self.free_running = False
                self.observed_at.clear()
            self._sample_due()

    def _deliver_output(self,items):
        if not items:
            return
        batch=items.copy()
        items.clear()
        if self.record:
            write_batch(self.record,self.session.clock,batch)
        if self.log_batch is not None:
            self.log_batch(batch)
        else:
            for text,_,_ in batch:
                self.log(text)

    def poll(self):
        if not self.active or self._in_device_call:
            return
        output=[]
        try:
            self._check_input()
            if not self.active:
                return
            if self.session.status == "error":
                raise RuntimeError(self.session.state()["error"])
            self._sample_due()
            job = self.preview_job or self.file_job
            configuration = isinstance(job,ConfigurationJob)
            if job is not None and not (configuration and job.awaiting_receipt):
                if job.is_alive():
                    if configuration and job.origin != job.state_key(self.session):
                        job.cancel.set()
                    if not self.process.is_alive():
                        self._finish("脚本进程退出", True)
                    return
                reading = job is self.file_job
                self.preview_job = self.file_job = None
                if job.error is not None:
                    self.pipe.send((False,job.error))
                elif reading:
                    raw,row=job.result
                    if row is not None:
                        self._event("project_input",**row)
                    self.pipe.send((True,raw))
                elif job.origin != job.state_key(self.session):
                    if configuration:
                        job.discard()
                    self.pipe.send((False,getattr(job,"stale_message","试走期间原现场已改变，请从当前位置重新试走")))
                elif configuration and job.path is not None:
                    job.awaiting_receipt = True
                    self.preview_job = job
                    self.pipe.send((True,job.result))
                else:
                    # Reading the live pose before and after a preview is a comparison,
                    # not a polling loop that needs the command clock to advance.
                    self.observed_at.clear()
                    self.pipe.send((True,job.result))
            if self.until is not None:
                if self._remaining_ticks():
                    return
                self.pipe.send((True, None))
                self.until = None
            deadline=monotonic()+.006
            commands=0
            output_chars=0
            for i in range(512):
                if i and (commands>=24 or output_chars>=32768 or monotonic()>=deadline):
                    break
                if not self.pipe.poll():
                    self._deliver_output(output)
                    if not self.process.is_alive():
                        self._finish("脚本进程退出", True)
                    return
                kind, *items = self.pipe.recv()
                if kind == "log":
                    output.append(items)
                    output_chars+=len(items[0])
                    continue
                commands+=1
                self._deliver_output(output)
                if kind == "script_source":
                    from .run_sources import store
                    try:
                        entry=store(self.last_record,*items)
                    except (OSError,TypeError,ValueError) as exc:
                        entry=dict(path=items[0],source_state="unavailable",reason=f"保存源码附件失败：{exc}")
                    self._event("script_source",**entry)
                elif kind == "call":
                    try:
                        self._dispatch(*items)
                    except (ValueError, KeyError, TypeError, RuntimeError) as exc:
                        self.pipe.send((False, str(exc)))
                    if self.until is not None or self.preview_job or items[0] in {"capture", "capture_set", "read_input", "show_image", "teach_steps", "_cspace", "_robot"}:
                        return
                elif kind == "debug_pause":
                    info = items[0]
                    self.debug_sources.update(info.pop("sources",{}))
                    self._resume_clock = self.session.status == "running"
                    if self._resume_clock:
                        self.session.pause()
                    self.debug_pause = info
                    self._event("debug_pause", file=info["file"], line=info["line"], function=info["function"])
                    return
                elif kind == "debug_values":
                    sent, self._watch_sent = self._watch_sent, None
                    if self._resume_after_watch is not None:
                        self.pipe.send(self._resume_after_watch)
                        self._resume_after_watch = None
                    elif self.debug_pause is not None and sent is not None:
                        current = self.debug_pause.get("watch_request")
                        if current == sent:
                            self.debug_pause["watch_results"] = items[0]
                        elif current:
                            self.watch_debug(*current)
                elif kind == "failure":
                    self.last_failure = dict(items[1], traceback=items[0])
                    self.log(items[0])
                    self._event("exception", traceback=items[0])
                    self._finish("脚本异常", True)
                    return
                elif kind == "done":
                    self._finish("脚本完成")
                    return
            self._deliver_output(output)
        except (EOFError, OSError, RuntimeError, ValueError) as exc:
            self._deliver_output(output)
            self._finish(f"脚本通信或仿真中断 {exc}", True)

    def _finish(self, reason, terminate=False):
        if self._device is not None:
            self.hardware.end_script(self._device.grant)
            self._device = None
        preview = self.preview_job
        for job in (self.file_job, self.preview_job):
            if job is not None:
                job.cancel.set()
        self.file_job = self.preview_job = None
        proc, pipe = self.process, self.pipe
        self.process = self.pipe = self.until = None
        self.debugging = False
        self.debug_sources.clear()
        self.debug_entry = None
        self.debug_pause = None
        self._watch_sent = None
        self._resume_after_watch = None
        self._resume_clock = False
        if self.input_pipe is not None:
            self.input_pipe.close()
            self.input_pipe = None
        if self.input_request is not None:
            self.input_request = None
            self.input_changed()
        if pipe is not None:
            pipe.close()
        try:
            if proc is not None and proc.pid is not None:
                if terminate and proc.is_alive():
                    proc.terminate()
                proc.join(0.15)
                if proc.is_alive():
                    proc.kill()
                    proc.join(0.25)
                if not proc.is_alive():
                    proc.close()
        finally:
            if self._worker_job is not None:
                self._worker_job.close()
                self._worker_job = None
        if isinstance(preview,ConfigurationJob):
            preview.discard_when_ready()
        try:
            if terminate:
                self.session.stop()
            else:
                self.session.end_live_jog()
                self.session.pause()
                self.session.stop_recording()
        except (OSError, RuntimeError, ValueError) as exc:
            self.session.pause()
            self.log(f"保存录像失败 · {exc}")
        if self.record:
            try:
                with self.record:
                    self._sample()
                    self._event("end", result=reason)
            except (OSError, RuntimeError, ValueError) as exc:
                reason = f"{reason} · 未能完整保存运行记录 · {exc}"
            finally:
                self.record = None
        self.last_result = reason
        self.log(reason)

    def stop(self):
        if self.active:
            self._finish("已中止脚本", True)
