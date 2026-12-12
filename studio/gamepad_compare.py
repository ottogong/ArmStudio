"""Run the normal B125 workbench in a dedicated Qt process and record its observed state."""
import sys
from pathlib import Path
from time import monotonic

from PySide6 import QtCore as C, QtWidgets as W

from .gamepad_exchange import SnapshotReader
from .gamepad_trace import FeedbackLog
from .project import Project
from .ui import MainWindow


def receive(project, source, folder):
    app = W.QApplication(["B125 手柄联调", "-platform", "offscreen"])
    app.setQuitOnLastWindowClosed(False)
    host = MainWindow(Project.open(project))
    host.show_tool("gamepad")
    pad = host.workbenches["gamepad"]
    pad.select_replay(source)
    if pad.mode.currentIndex() != 0:
        raise ValueError("联调按项目的关节点动映射进行，请在手柄工作台保存关节模式")
    joints = pad.jog.session.joints()
    if set(joints) != {"J1", "J2"} or any(j["kind"] != "hinge" for j in joints.values()):
        raise ValueError("请选择含 J1、J2 两个转轴的一代模型")
    mapping = {b.axis: dict(joint=b.joint, rate=b.rate, inverse=b.inverse,
                            limits=[joints[b.joint][k] for k in ("minimum", "maximum")])
               for b in pad._bindings()}
    probe = SnapshotReader(source)
    pending = True
    opened = monotonic()
    released = None
    log = FeedbackLog(folder/"3d.jsonl", "ArmStudio", mapping, "rad", "MuJoCo position actuator", pad.deadzone.value())

    def record():
        phase = "waiting" if pending else pad.jog.phase
        frame = pad.reader.previous if pad.reader and phase != "off" else None
        state = host.session.state()
        values = {n: [v["target"], v["value"]] for n, v in state["joints"].items()}
        log.sample(frame, phase, state["time"], values, pad.jog.reason)

    def inspect():
        nonlocal pending, released
        if pending:
            try:
                probe.read()
            except ValueError:
                pass
            else:
                pending = False
                pad.start_button.click()
        if not pad.frequency.isActive():
            record()
        if not pending and pad.jog.phase == "off" and released is None:
            released = monotonic()
        if ((folder/"STOP").exists() or (pending and monotonic()-opened > 60)
                or (released is not None and monotonic()-released > .4)):
            app.quit()

    # The workbench's 20 ms poll is connected first. Record the actual frame it used and the
    # Session result after that poll; consuming a second independent reader here could mislabel it.
    pad.frequency.timeout.connect(record)
    timer = C.QTimer(interval=30)
    timer.timeout.connect(inspect)
    timer.start()
    try:
        app.exec()
    finally:
        timer.stop()
        pad.release_control()
        record()
        log.close()
        host.close()
    if log.error:
        raise OSError(log.error)


if __name__ == "__main__":
    receive(*(Path(p).resolve() for p in sys.argv[1:]))
