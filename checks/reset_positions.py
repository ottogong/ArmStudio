"""在临时工程核对自定义复位、零时刻反馈和 F5 子进程。"""
import json
from math import cos, dist, radians, sin, tau
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio.control import Session
from studio.editor_api import candidates, context, example
from studio.example_workspace import copy_template
from studio.headless import freeze, open_project
from studio.scene import make_object
from studio.script_pump import run_to_end
from studio.scripting import ScriptRunner


def check_start(arm, expected):
    state, sensors = arm.state(), arm.sensors()
    assert state["time"] == arm.clock == 0 and state["status"] == "paused"
    assert state["command_timestamp"] is None
    assert all(s["time"] == 0 for s in sensors.values())
    for name, q in expected.items():
        joint = state["joints"][name]
        assert joint["value"] == joint["target"] == sensors[name + "_position"]["value"] == q
        assert joint["velocity"] == sensors[name + "_velocity"]["value"] == 0
        if name + "_MT6701" in sensors:
            drive = joint["drive"]
            assert drive["servo_target"] == drive["rate_target"] == q
            assert drive["rate_velocity"] == drive["lost_angle"] == 0
            assert sensors[name + "_MT6701"]["raw_count"] == round(q * 16384 / tau) % 16384


def reject(arm, positions, **kwargs):
    def snapshot():
        return (arm.engine.state(), arm.sensors(), arm.reset_generation, arm.status, arm.command_timestamp,
                arm.engine.data.qpos.tolist(), arm.engine.data.qvel.tolist())

    before = snapshot()
    try:
        arm.reset(positions, **kwargs)
    except ValueError:
        pass
    else:
        raise AssertionError(f"错误输入未被拒绝 {positions!r} {kwargs!r}")
    assert before == snapshot()


def direct(project):
    with open_project(project.root) as arm:
        default = {k: v["value"] for k, v in arm.joints().items()}
        target = {"J1": radians(-15), "J2": radians(60)}
        tip = freeze(arm).point(target)["xyz"]
        arm.schedule([(1., {"J1": radians(45)})])
        arm.wait(.20)
        for bad in ([], {"J1": .1, "missing": 1}, {"J2": 99}, {"J1": float("nan")}, {"J1": True}):
            reject(arm, bad)
        previous = arm.joints()["J1"]["target"]
        arm.step()
        assert arm.joints()["J1"]["target"] != previous  # 拒绝后原轨迹仍在执行
        arm.reset(target)
        check_start(arm, target)
        assert dist(arm.pose()["pos"], tip) < 1e-10
        arm.wait(.05)
        assert all(j["target"] == target[name] for name, j in arm.joints().items())
        arm.reset(positions={"J2": radians(75)})
        check_start(arm, {**default, "J2": radians(75)})
        if project.root.name == "V1_B125":
            for sign, key in ((-1, "minimum"), (1, "maximum")):
                arm.reset({"J2": radians(sign * 135)})
                assert arm.joints()["J2"]["value"] == arm.joints()["J2"][key]
                reject(arm, {"J2": radians(sign * 135.000001)})
        else:
            for a, b in ((-52, 19), (118, 160)):
                arm.reset({"J1": radians(a), "J2": radians(b)})
                for key, angle in (("J1", a), ("J2", b)):
                    assert abs(arm.joints()[key]["value"] - radians(angle)) <= 5e-12
        arm.reset({})
        check_start(arm, default)
        arm.reset(target)
        arm.reset()
        check_start(arm, default)


def desktop(project):
    entry = project.root / "scripts/reset_test.py"
    entry.write_text("""from math import radians
arm.wait(.02)
arm.reset({"J2": radians(85)})
arm.set_target("J2", radians(90))
arm.wait(.02)
arm.reset(positions={"J1": radians(30), "J2": radians(60)})
assert arm.state()["time"] == 0
assert arm.joints()["J2"]["value"] == radians(60)
try:
    arm.reset({"J1": 99})
except ValueError:
    pass
else:
    raise AssertionError("未拒绝超限输入")
""", encoding="utf8")
    with Session(project, render=False) as arm:
        assert [c[0] for c in candidates(context('arm.reset({"J1": radians(30), "'), arm)] == ["J2"]
        exec(example("reset", arm), {"arm": arm})
        check_start(arm, {"J1": radians(30), "J2": radians(60)})
        arm.reset()
        messages = []
        runner = ScriptRunner(arm, messages.append)
        runner.start(entry, command_clock=True)
        run_to_end(runner)
        assert runner.last_result == "脚本完成", messages
        check_start(arm, {"J1": radians(30), "J2": radians(60)})
        rows = [json.loads(line) for line in runner.last_record.read_text("utf8").splitlines()]
        resets = [i for i, row in enumerate(rows) if row["event"] == "reset"]
        assert len(resets) == 2
        for i, angle in zip(resets, (85, 60)):
            first = rows[i + 1]
            assert first["event"] == "sample" and first["t"] == rows[i]["t"] == 0
            assert first["joints"]["J2"]["target"] == radians(angle)


def check_blocks(project):
    # 在临时双轴工程中构造不同高度、不同初始朝向的方块。
    first = make_object("红块", "block")
    first.update(pos=[.15, .15, .025], euler=[0, 0, radians(15)])
    second = make_object("blue", "block")
    second.update(pos=[-.12, .15, .03], size=[.06, .06, .06])
    tilted = make_object("tilted", "block")
    tilted.update(pos=[.3, .35, .04], euler=[.2, 0, 0])
    project.data["scene"].extend([first, second, tilted, make_object("zone", "target")])
    project.save()
    manifest = project.root / "project.json"
    original = manifest.read_bytes()

    with open_project(project.root) as arm:
        defaults = {k: j["value"] for k, j in arm.joints().items()}
        initial = arm.engine.data.qpos.copy()
        layout = {"红块": (-170, 120, -35), "blue": [130.5, 210, 90]}
        assert [x[0] for x in candidates(context('arm.reset(blocks={"红'), arm)] == ["红块"]
        rest = candidates(context('arm.reset({"J1": 0}, blocks={"blue": (0, 1, 2), "'), arm)
        assert "红块" in {x[0] for x in rest} and not {"blue", "tilted", "zone"} & {x[0] for x in rest}
        assert "arm.reset(blocks=" in example("reset", arm)
        arm.reset({"J1": radians(23)}, blocks=layout)
        check_start(arm, {**defaults, "J1": radians(23)})
        for name, (x, y, yaw) in layout.items():
            pose = arm.frames().pose("object:" + name)
            z = .025 if name == "红块" else .03
            assert dist(pose["pos"], (x / 1000, y / 1000, z)) < 1e-12
            # 世界偏航角为绝对值，不能再叠加模板中的 15°。
            assert dist([row[0] for row in pose["T"][:3]],
                        (cos(radians(yaw)), sin(radians(yaw)), 0)) < 1e-12

        arm.schedule([(1., {"J1": radians(45)})])
        arm.wait(.02)
        for bad in ([], {"missing": (0, 0, 0)}, {"zone": (0, 0, 0)}, {"tilted": (0, 0, 0)},
                    {"红块": (0, 0)}, {"红块": (True, 0, 0)}, {"红块": ("1", 0, 0)},
                    {"红块": (0, float("inf"), 0)}, {"红块": (1, 2, 3), "blue": (0, 0, float("nan"))}):
            reject(arm, {"J1": 0}, blocks=bad)
        reject(arm, {"J2": 99}, blocks=layout)
        previous = arm.joints()["J1"]["target"]
        arm.step()
        assert arm.joints()["J1"]["target"] != previous
        arm.reset(blocks={"红块": (60, 65, 0)})
        check_start(arm, defaults)
        assert not arm.engine.data.qvel.any()
        assert dist(arm.state()["objects"]["blue"], (-.12, .15, .03)) < 1e-12
        arm.reset()
        assert (arm.engine.data.qpos == initial).all()

        entry = project.root / "scripts/reset_blocks.py"
        entry.write_text("""from math import dist, radians
arm.wait(.02)
arm.reset(blocks={"红块": (10, 60, 90)})
assert abs(arm.frames().pose("object:红块")["T"][1][0] - 1) < 1e-12
arm.reset({"J2": radians(85)}, blocks={"blue": (-80, 190, -45)})
assert dist(arm.state()["objects"]["blue"], (-.08, .19, .03)) < 1e-12
""", encoding="utf8")
        messages = []
        runner = ScriptRunner(arm, messages.append)
        runner.start(entry, command_clock=True)
        run_to_end(runner)
        assert runner.last_result == "脚本完成", messages
        check_start(arm, {**defaults, "J2": radians(85)})
        rows = [json.loads(line) for line in runner.last_record.read_text("utf8").splitlines()]
        samples = [rows[i + 1] for i, row in enumerate(rows) if row["event"] == "reset"]
        assert len(samples) == 2
        assert all(row["event"] == "sample" and row["t"] == 0 for row in samples)
        assert dist(samples[0]["objects"]["红块"], (.01, .06, .025)) < 1e-12
        assert samples[1]["qpos"] == arm.engine.data.qpos.tolist()
        arm.reset(blocks={})
        assert (arm.engine.data.qpos == initial).all()
    assert manifest.read_bytes() == original


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        for model in ("V1_B125", "V2_J1_J2"):
            project = copy_template(ROOT / "examples" / model, Path(tmp) / model)
            direct(project)
            desktop(project)
            print(model, "直接会话与 F5 复位通过")
        check_blocks(copy_template(ROOT / "examples/V2_J1_J2", Path(tmp) / "blocks"))
        print("方块布局、联合复位、错误回滚、F5 与零时刻回放首帧通过")
        project = copy_template(ROOT / "examples/Arm500_R2", Path(tmp) / "R2")
        with open_project(project.root) as arm:
            arm.reset({"jaw": .004})
            check_start(arm, {"jaw": .004})
            assert arm.joints()["jaw_follower"]["value"] == .004
            reject(arm, {"jaw_follower": .006})
            print("R2 移动关节与从动轴通过")
