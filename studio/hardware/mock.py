"""Time-compressed test bench with fault injection and synthetic, paired observations."""
from math import sin, pi
from time import monotonic

from .bench_description import describe
from .xh09_presets import presets, prepare_preset, SWEEP_STEPS


def _trace(action, params):
    from .curve_xh09 import Preset, preview_preset
    p = params
    mode = action.removeprefix("test_")
    if mode == "joint":
        mode = "jog"
    size = p.get("distance") or p.get("radius") or p.get("count") or (
        SWEEP_STEPS[p["degrees"]] if mode == "sweep" else 2800)
    curve = p.get("curve", "ramp" if mode == "sweep" else "quintic")
    axis = p.get("axis", {"leg": 1, "sweep": 1, "elbow": 2}.get(mode, 0))
    variant = Preset(mode, "trapezoid" if curve == "ramp" else curve, size, axis,
                     p.get("period_ms", 4 if mode == "sweep" else 0))
    return preview_preset(variant, angle=p.get("angle", 90), direction=p.get("direction", "A"))


class MockRobotDriver:
    port = "mock://bench"
    idle_poll_s = .2
    hold_poll_s = .05

    def __init__(self, joints=("J1", "J2"), *, duration=.8, settle_s=1.0, hold_s=30.0):
        self.names = tuple(joints)
        if not self.names or len(set(self.names)) != len(self.names):
            raise ValueError("Expected unique joint names")
        self.bench = self.names == ("J1", "J2")
        self.duration, self.settle_s, self.hold_s = duration, settle_s, hold_s
        self.connected = False
        self.log = lambda direction, text: None
        self.fault = None
        self.opens = self.beats = self.starts = 0
        self._held_at = None

    def presets(self):
        if self.bench:
            return presets()
        return {"test_jog": {"joint": list(self.names), "degrees": [1, 5, 10]}}

    def capabilities(self):
        return describe(dict(id="mock", name="MockRobot", kind="simulator", firmware="virtual",
                    transport="memory", baud=None, joints=list(self.names), is_mock=True,
                    actions=["hold", "release", "stop", *self.presets()]), self.presets(), self.bench)

    def inject(self, failure):
        if failure not in ("disconnect", "timeout", "malformed", "firmware"):
            raise ValueError(failure)
        self.fault = failure

    def _check(self):
        failure, self.fault = self.fault, None
        if failure == "timeout":
            raise TimeoutError("mock timeout")
        if failure == "disconnect" or not self.connected:
            raise ConnectionError("mock disconnected")
        if failure:
            raise RuntimeError("mock " + failure)

    def connect(self):
        self.opens += 1
        self.connected = True
        self._large_ready = False
        self._direction = "A"
        self._held_at = None
        self._last = {}
        return self.status()

    def disconnect(self):
        self.connected = False
        self._held_at = None

    def _frame(self, phase, reason, **data):
        held = self._held_at is not None
        left = self.hold_s - monotonic() + self._held_at if held else 0
        if held and left <= 0:
            self._held_at = None
            self._last = {}
            return self._frame("IDLE", "EXPIRED")
        frame = dict(phase=phase, reason=reason, holding=held, remaining_ms=int(left*1000),
                     enabled=(1 << len(self.names))-1 if held or reason == "RUN" else 0, **data)
        self.log("rx", f"{phase} {reason}")
        return frame

    def status(self):
        self._check()
        if self._held_at is not None:
            self.beats += 1
        self.log("tx", "heartbeat" if self._held_at is not None else "status")
        return self._frame("DONE", "DONE", **self._last) if self._last else self._frame("IDLE", "IDLE")

    def hold(self, cancel):
        self._check()
        if cancel.is_set():
            raise InterruptedError()
        self._held_at = monotonic()
        self._large_ready = False
        self._last = {}
        self.log("tx", "hold")
        return self.status()

    def release(self):
        self._check()
        self.log("tx", "release")
        self._held_at = None
        self._last = {}
        return self._frame("IDLE", "STOP")

    def stop(self):
        self._large_ready = False
        return self.release()

    def validate(self, action, params, holding):
        if not self.bench:
            if (action != "test_jog" or set(params) != {"joint", "degrees", "confirmed"}
                    or params["joint"] not in self.names or type(params["degrees"]) is not int
                    or params["degrees"] not in (1, 5, 10) or params["confirmed"] is not True):
                raise ValueError("无效模拟预设")
            return
        preset = prepare_preset(action, params, holding)
        if preset.leg_direction != self._direction:
            raise ValueError("分程方向不符")
        if params.get("radius") == 100 and params["mounted"] and not self._large_ready:
            raise ValueError("本次连接需先完成装配状态下的 8 mm 五次小圆")
        if holding:
            age = monotonic() - self._held_at if self._held_at else self.hold_s
            if preset.fresh_hold and (self._last or age < self.settle_s):
                raise ValueError("需要新保持且至少静置 1 秒")
            if self.hold_s-age < preset.required_ms/1000:
                raise ValueError("剩余保持时间不足")

    def execute(self, action, params, cancel, progress):
        self._check()
        self.validate(action, params, self._held_at is not None)
        self._large_ready = False
        trace = _trace(action, params) if self.bench else None
        self.starts += 1
        self.log("tx", action)
        for i in range(51):
            if cancel.wait(self.duration/50 if i else 0):
                raise InterruptedError()
            self._check()
            if self._held_at is not None:
                self.beats += 1
                if monotonic()-self._held_at >= self.hold_s:
                    raise TimeoutError("mock hold expired")
            f = i/50
            counts = dict.fromkeys(self.names, 0)
            if trace is not None:
                t = trace.total_s*f
                at = max(0, int(trace.pulse_s.searchsorted(t, side="right"))-1)
                angles = {"J1": 0., "J2": 90.}
                for k, name in enumerate(trace.names):
                    angles[name] = float(trace.pulse_angle[at, k])
                    counts[name] = int(trace.edges_s[k].searchsorted(t, side="right"))
            else:
                angles = dict.fromkeys(self.names, 0.)
                angles[params["joint"]] = params["degrees"]*sin(pi*f)**2
                counts[params["joint"]] = round(2*params["degrees"]*f)
            self._last = dict(angles=angles, counts=counts, index=i, total=50,
                              feedback={k: v+.05*sin(2*pi*f) if 0 < i < 50 else v for k, v in angles.items()})
            if i < 50:
                progress(self._frame("MOVE", "RUN", **self._last))
        if action == "test_leg":
            self._direction = "B" if params["direction"] == "A" else "A"
        if action == "test_circle":
            self._large_ready = params["mounted"] and params["radius"] == 8 and params["curve"] == "quintic"
        return self.status()

    def observation(self, action, params, data):
        return dict(commanded_deg=data.get("angles", {}), measured_deg=data.get("feedback", {}),
                    aligned=bool(data.get("angles")), pulses=data.get("counts", {}))
