"""在独立现场计算工程脚本所需的动力学试走摘要。"""
from dataclasses import asdict
from math import isfinite
from threading import Event, Thread

from .motion_trial import trial
from .waypoints import MAX_POINTS


def check_options(points, max_samples, settle_s):
    if not isinstance(points, (list, tuple)) or len(points) > MAX_POINTS:
        raise ValueError(f"试走路点须为列表或元组，最多 {MAX_POINTS} 个")
    if type(max_samples) is not int or not 0 <= max_samples <= 600:
        raise ValueError("max_samples 须为 0 至 600 的整数，0 只返回汇总")
    try:
        valid_settle = type(settle_s) in (float, int) and isfinite(settle_s) and settle_s >= 0
    except OverflowError:
        valid_settle = False
    if not valid_settle:
        raise ValueError("settle_s 须为非负的有限秒数")


def summarize(shadow, points, limits, max_samples, settle_s, cancelled=lambda: False):
    start_time = shadow.clock
    joint_units = {name: "rad" if joint.kind == "hinge" else "m"
                   for name, joint in shadow.engine._joints.items()}
    run = trial(shadow, points, limits=limits, cancelled=cancelled, settle_s=settle_s,
                max_samples=max(6, max_samples))
    report = dict(vars(run), ok=run.ok, complete=run.complete, start_time=start_time,
                  units={"time": "s", "tip_position": "m", "tip_error": "m",
                         "speed": "m/s", "contact_distance": "m", "joint_position": joint_units,
                         "joint_speed": {n: unit + "/s" for n, unit in joint_units.items()}})
    frames = run.samples if max_samples else []
    if len(frames) > max_samples:
        if max_samples == 1:
            frames = frames[-1:]
        else:
            frames = [frames[round(i * (len(frames) - 1) / (max_samples - 1))] for i in range(max_samples)]
    report["samples"] = [asdict(frame) for frame in frames]
    return report


class PreviewJob(Thread):
    def __init__(self, session, points, limits, max_samples, settle_s):
        super().__init__(name="ArmStudio script trajectory preview", daemon=True)
        check_options(points, max_samples, settle_s)
        self.args = points, limits, max_samples, settle_s
        self.cancel = Event()
        self.result = self.error = None
        self.shadow = session.fork()
        self.origin = self.state_key(session)

    @staticmethod
    def state_key(session):
        return (id(session.engine), session.reset_generation, session.clock, session.command_timestamp)

    def run(self):
        try:
            with self.shadow as shadow:
                self.result = summarize(shadow, *self.args, cancelled=self.cancel.is_set)
        except Exception as exc:
            self.error = str(exc)
        finally:
            self.shadow = None
