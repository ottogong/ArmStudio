"""Headless integration of the virtual controller with a genuine 3-axis MuJoCo model."""
from pathlib import Path
import runpy
import sys

import mujoco as mj
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio.control import Session
from studio.hardware.cartesian import AXES, TRAVEL, VirtualCartesianRobot
from studio.hardware.feedback import Observer, Projection
from studio.hardware.service import HardwareService


def check(session):
    engine = session.engine
    assert engine.model.opt.timestep == session.dt == .002
    for name, travel in zip(AXES, TRAVEL):
        joint = engine._joints[name]
        assert joint.kind == "slide" and joint.minimum == 0 and joint.maximum == travel/1000
    service = HardwareService(VirtualCartesianRobot(time_scale=0.))
    projection = Projection(engine)
    observer = Observer(service, session)
    preview = mj.MjData(engine.model)
    try:
        service.connect().result(timeout=3)
        service.enable(True)
        for mm in ((0, 0, 0), (40, 20, 10), TRAVEL, (212, 51, 72)):
            params = dict(zip("xyz", mm), feed=80, confirmed=True)
            service.start("move_xyz", params).result(timeout=3)
            frame = observer.snapshot()
            for source in ("commanded", "measured"):
                pose = projection.pose(frame, source)
                assert set(pose) == set(AXES)
                assert np.allclose(projection.xy(frame, source), mm[:2])
                assert np.allclose(engine.forward(pose)["pos"], np.array(mm)/1000)
                for name, q in pose.items():
                    preview.joint(name).qpos[0] = q
                mj.mj_forward(engine.model, preview)
                assert np.allclose(preview.site("tip").xpos, np.array(mm)/1000)
                assert preview.ncon == 0
            assert not np.any(engine.data.qpos)
    finally:
        service.close()
    # Test the actual position drives separately. No sensor data is written to the simulator.
    for mm in (TRAVEL, (0, 0, 0), (160, 36, 88), (201, 155, 10)):
        target = np.array(mm)/1000
        for name, q in zip(AXES, target):
            session.set_target(name, q)
        for _ in range(1250):
            session.step()
            assert np.isfinite(engine.data.qvel).all() and not engine.data.ncon
            assert np.all(engine.data.qpos >= -1e-6) and np.all(engine.data.qpos <= np.array(TRAVEL)/1000+1e-6)
        assert np.allclose(engine.data.site("tip").xpos, target, atol=1e-6)
        assert np.allclose(engine.data.qvel, 0, atol=1e-6)
    assert np.isclose(engine.data.time, 10)
    runpy.run_path(str(ROOT/"examples/VirtualCartesian/scripts/01_probe.py"), init_globals=dict(arm=session))
    assert np.allclose(session.pose()["pos"], [.05, .165, .01], atol=.0001)
    assert "PySide6" not in sys.modules
    print("PASS XYZ real MuJoCo projection, full travel, 5000 steps at 2 ms, four probe points")


if __name__ == "__main__":
    with Session.load(ROOT/"examples/VirtualCartesian", render=False) as session:
        check(session)
    if "--render" in sys.argv:
        from studio.viewport_ghosts import PosePreview
        with Session.load(ROOT/"examples/VirtualCartesian", render=True) as scene:
            preview = PosePreview(scene.engine)
            try:
                def draw(x):
                    layers = [(dict(X=x, Y=.11, Z=.04), (.12, .75, .61, .8))]
                    return preview.render(480, 360, 125, -25, .83, (.125, .11, .10), layers).copy()

                diff = np.count_nonzero(np.any(draw(.03) != draw(.23), axis=2))
                assert diff > 1000 and not np.any(scene.engine.data.qpos)
                print("PASS rendered ghost pixels changed", diff)
            finally:
                preview.close()
