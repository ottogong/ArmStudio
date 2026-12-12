"""以数据断言核对动力学、规划、资源迁移和分件装配。"""
import json
from math import dist, hypot
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio.control import Session
from studio.project import Project
from studio import robot
from studio.planning import plan_position


def verify_bench():
    with Session.load(ROOT / "examples/bench/project.json") as arm:
        def push():
            arm.reset()
            arm.wait(.2)
            before = arm.state()["objects"]["cube"]
            arm.schedule([(1.1, {"shoulder": .45, "elbow": 0})])
            touch = 0
            max_fk = 0
            deepest = 0
            for _ in range(round(1.4 / arm.dt)):
                arm.step()
                state = arm.state()
                max_fk = max(max_fk, dist(arm.engine.forward()["pos"], state["tip"]["pos"]))
                for c in state["contacts"]:
                    pair = {c["a"], c["b"]}
                    if pair == {"paddle", "cube"}:
                        touch += 1
                    deepest = min(deepest, c["distance"])
            after = state["objects"]["cube"]
            horizontal = dist(before[:2], after[:2])
            assert touch and horizontal > .01, (touch, before, after)
            assert max_fk < .0001
            assert abs(after[2] - .025) < .001
            assert deepest > -.001, f"接触穿入超过 1 mm：{deepest:.6f} m"
            assert not state["error"]
            return dict(initial=before, final=after, horizontal_m=horizontal, tip_contacts=touch,
                        max_fk_error_m=max_fk, worst_contact_distance_m=deepest)
        first, repeat = push(), push()
        assert dist(first["final"], repeat["final"]) < 1e-8
        arm.reset()
        arm.set_target("elbow", -.4)
        arm.wait(.8)
        unloaded = abs(arm.joints()["elbow"]["value"] + .4)
        assert unloaded < .02
        arm.pause()
        clock = arm.clock
        arm.advance(20)
        assert arm.clock == clock
        arm.step()
        assert arm.clock > clock
        try:
            arm.set_target("elbow", 50)
        except ValueError:
            pass
        else:
            raise AssertionError("越界命令被接受")
        desired = arm.engine.forward({"shoulder": -.32, "elbow": -.41})["pos"]
        plan = plan_position(arm.engine, desired)
        assert plan["ok"], plan
        arm.trajectory(plan["points"])
        arm.wait(.3)
        reached = dist(desired, arm.pose()["pos"])
        assert reached < .001
        failure = plan_position(arm.engine, [0, 0, 2])
        assert not failure["ok"]
        return dict(push=first, reset_repeat_m=dist(first["final"],repeat["final"]),
                    unloaded_rad=unloaded, ik_final_error_m=reached, unreachable=failure["reason"])


def verify_parts(tmp):
    project = Project.create(tmp / "parts")
    robot.add_link(project, "slide", "base", kind="slide", pos=(0,0,.12),
                   axis=(1,0,0), limits=(0,.08))
    robot.set_tip(project, "slide", (.03,0,0))
    # A closed tetrahedron with 10 mm edges along the three coordinate axes.
    mesh = tmp / "毫米零件.obj"
    mesh.write_text("v 0 0 0\nv 10 0 0\nv 0 10 0\nv 0 0 10\n"
                    "f 1 3 2\nf 1 2 4\nf 1 4 3\nf 2 3 4\n", encoding="ascii")
    robot.import_mesh(project, mesh, "slide", unit="mm")
    robot.import_mesh(project, mesh, "slide", unit="mm", pos=(.015,0,0))
    project.save()
    # Import the composed robot into a second project, including its assets.
    portable = Project.create(tmp / "外部项目")
    robot.import_robot(portable, project.root / project.data["robot"])
    portable.save()
    moved = portable.save_as(tmp / "复制项目")
    mesh.unlink()
    tree = ET.fromstring(robot.read_robot(moved))
    assert len(tree.findall(".//body[@name='slide']/geom[@type='mesh']")) == 2
    assert all(m.get("scale") == "0.001 0.001 0.001" for m in tree.findall("asset/mesh"))
    with Session(moved) as arm:
        start = arm.pose()["pos"]
        arm.set_target("slide_joint", .04)
        arm.wait(1.4)
        end = arm.pose()["pos"]
        assert abs(end[0]-start[0]-.04) < .001
        assert hypot(end[1]-start[1], end[2]-start[2]) < .0001
    path = next(iter(robot.asset_files(moved.root / moved.data["robot"])))
    path.unlink()
    try:
        Project.open(moved.root)
    except FileNotFoundError as exc:
        assert path.name in str(exc)
    else:
        raise AssertionError("缺失网格未报错")
    return dict(mesh_scale=.001, visual_parts=2, restored_slide_travel_m=end[0]-start[0])


def main():
    with TemporaryDirectory() as tmp:
        report = dict(bench=verify_bench(), parts=verify_parts(Path(tmp)))
    out = json.dumps(report, indent=2, ensure_ascii=False)
    (ROOT/"evidence/core.json").write_text(out+"\n", encoding="utf-8")
    print(out)


if __name__ == "__main__":
    main()
