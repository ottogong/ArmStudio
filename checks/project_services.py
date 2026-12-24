"""真实临时工程的事务、归档与仿真时钟。无需 Qt、相机、设备。"""
from copy import deepcopy
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio.headless import advance_batch, advance_for, open_project
from studio.model_service import ModelService as Model, RobotImport
from studio.project import Project
from studio.project_service import ProjectService
from studio.scheduler import SimulationScheduler


def reject(call, *args, **kwargs):
    try:
        call(*args, **kwargs)
    except (ValueError, RuntimeError, OSError):
        return
    raise AssertionError(f"accepted {call.__name__}")


def project_checks(root):
    with ProjectService.create(root/"empty") as initial:
        old = deepcopy(initial.project.data)
        manifest = initial.project.root/"project.json"
        raw = manifest.read_bytes()
        initial.session.start()
        initial.session.advance(3)
        reject(initial.change, lambda p: Model.apply(p, "base", "", dict(pos="nan 0 0", euler="0 0 0")))
        reject(initial.change, lambda p: Model.apply(p, "scene", "cube", {"mass": -1}))
        reject(initial.change, lambda p: Model.add_object(p, "cube", "block"))
        with patch("studio.project.atomic_write", side_effect=OSError("disk")):
            reject(initial.change, lambda p: Model.remove_object(p, "cube"))
        assert initial.session.status == "running" and initial.session.clock == 3*initial.session.dt
        assert raw == manifest.read_bytes() and old == initial.project.data
        with initial.change(lambda p: Model.add_object(p, "part", "block"), persist=False) as draft:
            assert draft.dirty and manifest.read_bytes() == raw
            reject(draft.export_archive, root/"draft.zip")
            draft.save()
            assert not draft.dirty and manifest.read_bytes() != raw
            with draft.save_as(root/"copy") as clone:
                assert clone.project.root != draft.project.root
                clone.export_archive(root/"transfer.zip")
                with ProjectService.restore_archive(root/"transfer.zip", root/"restored") as restored:
                    assert restored.project.data == clone.project.data
                    assert restored.project.root == root/"restored"
                    restored.session.step()
    assert initial.closed
    reject(initial.save)


def model_checks(root):
    with ProjectService.create(root/"model") as p:
        fields = dict(name="slider", parent="base", kind="slide", pos="0，0，.2", axis=[1, 0, 0],
                      range="-.2 .2", ref="0")
        with p.change(lambda project: Model.add_link(project, fields)) as arm:
            joint = arm.description["joints"][0]["name"]
            assert arm.session.joints()[joint]["maximum"] == .2
            fields.update(range="-.1 .1", ref=.02)
            with arm.change(lambda project: Model.apply(project, "joint", joint, fields)) as revised:
                assert revised.session.joints()[joint]["maximum"] == .1
            reject(arm.change, lambda project: Model.remove_object(project, "cube"))
    with ProjectService.open(root/"model") as p:
        def edit(project):
            Model.apply(project, "link", "slider", dict(parent=None, pos="0 0 .25"))
            Model.apply(project, "base", "", dict(pos="0 .1 0", euler=[0, 0, 1]))
            Model.set_tip(project, dict(link="slider", pos="0 0 .1"))
        with p.change(edit, base_changed=True) as revision:
            assert revision.project.data["base"]["pos"] == [0, .1, 0]
            assert abs(revision.session.pose()["pos"][2]-.35) < 1e-10
        reject(p.save)  # 不能用旧窗口覆盖已修改过的模型版本。
    with ProjectService.open(ROOT/"examples/bench", profile=root/"settings") as s:
        assert s.project.root.is_relative_to(root)
        disk = Project.open(s.project.root)
        (disk.root/"scripts"/"another.py").write_text("pass\n")
        disk.data["scripts"].append("scripts/another.py")
        disk.save()
        with s.change(lambda p: Model.remove_object(p, "cube")) as new:
            assert new.project.data["scripts"][-1] == "scripts/another.py"
    with ProjectService.open(ROOT/"examples/Arm500_R2", profile=root/"settings") as s:
        proposal = RobotImport.prepare(s.project, ROOT/"examples/bench/robot/robot.xml")
        assert proposal.conflicts
        reject(s.change, proposal.install)
        with s.change(lambda p: proposal.install(p, approved=proposal.conflicts)) as new:
            assert "shoulder" in new.session.joints()


def scheduler_checks(root):
    path = root/"model"
    with open_project(path) as arm, open_project(path) as reference:
        now = [0.]
        clock = SimulationScheduler(arm, clock=lambda: now[0])
        clock.transport("start")
        now[0] = .0125
        clock.tick()
        assert arm.clock == .012
        now[0] += .001
        clock.set_speed(2.)
        now[0] += .00125
        clock.tick()
        assert np.isclose(arm.clock, .016)
        clock.transport("pause")
        now[0] += 2
        clock.tick()
        assert np.isclose(arm.clock, .016)
        clock.transport("step")
        assert np.isclose(arm.clock, .018) and arm.status == "paused"
        clock.transport("start")
        clock.set_speed(10.)
        now[0] += .25
        clock.tick()
        assert clock.catchups > 0 and np.isclose(clock.dropped_wall_s, .17)
        assert clock.dropped_steps == 200 and clock.events[-1]["budget"] == 200
        assert np.isclose(arm.clock, .418)
        clock.transport("stop")
        assert arm.status == "stopped"
        clock.transport("reset")
        assert arm.status == "paused" and arm.clock == 0
        assert clock.run_for(.0041) == advance_for(reference, .0041) == 3
        assert clock.run_steps(200) == advance_batch(reference, 200) == 200
        assert np.array_equal(arm.engine.data.qpos, reference.engine.data.qpos)
        assert np.array_equal(arm.engine.data.qvel, reference.engine.data.qvel)
        cancel = Event()
        cancel.set()
        assert clock.run_steps(500, cancelled=cancel) == 0
        reject(clock.run_steps, True)
        reject(clock.run_for, float("nan"))
        reject(clock.set_speed, -1)
        assert arm.clock == reference.clock
        clock.bind(reference)
        assert not clock.transport_paused and not clock.events


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        root = Path(directory)
        project_checks(root)
        model_checks(root)
        scheduler_checks(root)
        assert "PySide6" not in sys.modules
    print("PASS project lifecycle, rollback, archive, model, scene, registry conflicts, fixed-step scheduling")
