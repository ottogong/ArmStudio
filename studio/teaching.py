"""在模型快照上拟合与修订示教。计算线程只接收值对象，回放由会话所有者发起。"""
from dataclasses import dataclass, field

from .teach_keyframes import Recording, TeachingModel
from .waypoints import check_model, export_script


@dataclass
class FrameHistory:
    changes: dict = field(default_factory=dict)
    past: list = field(default_factory=list)
    future: list = field(default_factory=list)

    def set(self, index, value):
        previous = self.changes.get(index)
        if value == previous:
            return
        self.past.append((index, previous, value))
        self.future.clear()
        self._write(index, value)

    def _write(self, index, value):
        if value is None:
            self.changes.pop(index, None)
        else:
            self.changes[index] = value

    def move(self, forward):
        source, dest = (self.future, self.past) if forward else (self.past, self.future)
        if not source:
            return None
        change = source.pop()
        dest.append(change)
        if isinstance(change, dict):
            self.changes = {} if forward else change.copy()
            return next(iter(change))
        index, before, after = change
        self._write(index, after if forward else before)
        return index

    def reset(self):
        if self.changes:
            self.past.append(self.changes.copy())
            self.future.clear()
            self.changes.clear()


def calculate(base, take, recording, snapshot, segment, settings, changes, signature, stop):
    if base is None:
        if take is None:
            take = recording.take(snapshot, segment, stop)
        base = take.extract(**settings, cancelled=stop)
    if signature and signature != base.signature:
        return base, None, "提取关键帧与草稿的指纹不一致"
    try:
        return base, base.revise(changes, stop), ""
    except ValueError as exc:
        return base, None, str(exc)


def fit(session, path, segment=0, *, cancelled=None, **settings):
    """无界面读取与拟合。保留记录段的初态、模型和逐步误差。"""
    source = Recording.read(path, cancelled)
    return source.take(TeachingModel.capture(session), segment, cancelled).extract(
        cancelled=cancelled, **settings)


def export(session, plan):
    check_model(session, plan.model)
    return export_script(session.project, plan)


def replay(session, plan):
    """从当前驱动目标入场。需要原始复演时使用 teach.play_targets。"""
    check_model(session, plan.model)
    plan.validate()
    start = {name: state["target"] for name, state in session.joints().items()
             if name in plan.model["drives"]}
    session.trajectory(plan.timed(start))
