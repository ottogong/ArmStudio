"""A virtual Cartesian gantry. Its controller is local to this adapter, with no physical transport."""
from dataclasses import dataclass
from math import isfinite, sin, tau

from .descriptions import base_fields, number


ID = "cartesian"
AXES = ("X", "Y", "Z")
TRAVEL = (300., 220., 120.)
FIELDS = {n.lower(): number(0., limit, target, "mm") for n, limit, target in zip(AXES, TRAVEL, (40., 20., 10.))}
FEED = number(1., 250., 80., "mm/s")
ACTIONS = {"move_xyz": dict(**FIELDS, feed=FEED), "park": dict(feed=FEED)}
GROUPS = {"planning": ("max_mm_s", "feedback_bias_mm")}
RANGES = {"max_mm_s": (1., 250.), "feedback_bias_mm": (-.5, .5)}


def parameters(name):
    return dict(planning=dict(max_mm_s=(160., 120., 60.)[AXES.index(name)], feedback_bias_mm=.02))


def validate(action, params, holding=False):
    if (holding or action not in ACTIONS or type(params) is not dict or params.get("confirmed") is not True
            or set(params) != set(ACTIONS[action]) | {"confirmed"}):
        raise ValueError("请按设备描述确认动作并传入完整参数")
    for field, spec in ACTIONS[action].items():
        v = params[field]
        if (type(v) not in (int, float) or not spec["minimum"] <= v <= spec["maximum"] or not isfinite(v)):
            raise ValueError(f'{field} ∈ [{spec["minimum"]}, {spec["maximum"]}] {spec["unit"]}')


@dataclass
class LinearTrace:
    names: tuple
    time_s: object
    position: object
    speed: object
    acceleration: object
    jerk: object
    total_s: float
    curve: str = "quintic"

    def series(self, metric):
        from .curves import Series
        if metric == "xy":
            return {"theory": Series(self.position[:, 0], self.position[:, 1])} if len(self.names) > 1 else {}
        data = getattr(self, metric)
        return {name: Series(self.time_s, data[:, i]) for i, name in enumerate(self.names)}


def path(profile, names, start, target, feed):
    """Fifth-order progress on a shared clock. Bound tool speed and each actuator's peak speed."""
    import numpy as np
    from .curves import scalar
    delta = np.array(target, dtype=float) - start
    limits = [profile["joints"][n]["planning"]["max_mm_s"] for n in names]
    duration = 1.875 * max(float(np.linalg.norm(delta)) / feed, float(np.max(np.abs(delta) / limits)))
    times = np.linspace(0., duration, 101) if duration else np.array([0.])
    q, v, a, j = scalar(duration or 1., 0, 0, "quintic", delta, times[:, None])
    q += start
    q[-1] = target
    return LinearTrace(names, times, q, v, a, j, duration)


def preview(profile, action, params, start):
    validate(action, params)
    target = [params.get(n.lower(), 0.) for n in AXES]
    return path(profile, AXES, start, target, params["feed"])


class VirtualCartesianRobot:
    """A standalone XYZ virtual device. No transport, firmware, physical position or pulse emulation."""
    port = "virtual://xyz"
    idle_poll_s = hold_poll_s = .2
    validate = staticmethod(validate)

    def __init__(self, *, time_scale=.05):
        if type(time_scale) not in (int, float) or not isfinite(time_scale) or time_scale < 0:
            raise ValueError("Invalid virtual time scale")
        self.time_scale = time_scale
        self.log = lambda direction, text: None
        self.connected = False
        self.opens = self.starts = 0

    def capabilities(self):
        caps = dict(id=ID, name="VirtualCartesianRobot", kind="virtual gantry", firmware="virtual",
                    transport="memory", baud=None, joints=list(AXES), is_mock=True,
                    actions=["stop", "release", *ACTIONS], observe_idle=True, planar_axes=list(AXES[:2]))
        modes = {key: dict(fields=fields, combinations=[{}], confirmation=[dict(
            prompt="confirm_action", field="confirmed")], hold="released") for key, fields in ACTIONS.items()}
        return base_fields(caps, unit="mm", kind="slide", sensors=["synthetic_position"],
                           preview=["axis", "presets", "xy"], modes=modes,
                           state_fields={"phase": "", "elapsed_s": "s", "speed_mm_s": "mm/s"},
                           limits="linear_limits")

    def presets(self):
        return {key: {name: [field["default"]] for name, field in fields.items()}
                for key, fields in ACTIONS.items()}

    def connect(self):
        self.connected = True
        self.opens += 1
        self.position = dict.fromkeys(AXES, 0.)
        self._frame = self._sample("IDLE", "IDLE")
        return self.status()

    def _sample(self, phase, reason, *, elapsed=0., speed=0., error=None):
        observed = {k: q+(error or {}).get(k, 0.) for k, q in self.position.items()}
        return dict(phase=phase, reason=reason, holding=False, enabled=7 if reason == "RUN" else 0,
                    elapsed_s=elapsed, speed_mm_s=speed, positions=self.position.copy(), feedback=observed)

    def status(self):
        if not self.connected:
            raise ConnectionError("virtual stage disconnected")
        return self._frame.copy()

    def hold(self, cancel):
        raise ValueError("此模拟平台不提供励磁保持")

    def execute(self, action, params, cancel, progress):
        from .profiles import default_profile
        return self.execute_profile(action, params, cancel, progress, default_profile(ID, AXES))

    def execute_profile(self, action, params, cancel, progress, profile):
        self.status()
        trace = preview(profile, action, params, [self.position[k] for k in AXES])
        self.starts += 1
        self.log("tx", action)
        last = 0.
        for i, t in enumerate(trace.time_s):
            if cancel.wait(float(t-last)*self.time_scale):
                raise InterruptedError()
            self.position = {n: float(trace.position[i, k]) for k, n in enumerate(AXES)}
            last = t
            done = i == len(trace.time_s)-1
            speed = sum(float(v)**2 for v in trace.speed[i])**.5
            error = {n: profile["joints"][n]["planning"]["feedback_bias_mm"]*sin(tau*i/100) for n in AXES}
            self._frame = self._sample("DONE" if done else "MOVE", "DONE" if done else "RUN",
                                       elapsed=float(t), speed=speed, error=error)
            if not done:
                progress(self.status())
        self.log("rx", "DONE")
        return self.status()

    def observation(self, action, params, data):
        if data["reason"] == "STOP":
            return {}
        return dict(commanded_mm=data["positions"].copy(), measured_mm=data["feedback"].copy(),
                    aligned=True, sample_time_s=data["elapsed_s"])

    def stop(self):
        self._frame = self._sample("IDLE", "STOP")
        return self.status()

    def release(self):
        return self.stop()

    def disconnect(self):
        self.connected = False
        self._frame = {}
        self.position = {}
