"""在三个不同放置点运行交付版 R2 脚本，按采帧时刻独立核对视觉、接触及推移。"""
from contextlib import redirect_stdout
from io import StringIO
import json
from math import dist
from pathlib import Path
import runpy
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio.control import Session
from studio.project import Project

STARTS_M = ((.070,.135),(.090,.145),(.050,.150))
SCRIPT = "scripts/03_camera_guided_push.py"
# 单次定位允许 2 mm。两次测量的推距与真值相差应小于 2 mm，侧向漂移限 4 mm。
# 动力学成功要求负 X 推移超过脚本规定的 20 mm，另有真实 left_pad/cube 接触。
TOL = dict(center_error_mm=2., push_error_mm=2., lateral_motion_mm=4., min_push_mm=20.)


class ObservedSession(Session):
    def __init__(self, project):
        super().__init__(project)
        self.touch_steps = 0
        self.first_touch = self.last_touch = None

    def step(self):
        super().step()
        if any({c["a"],c["b"]} == {"left_pad","cube"} for c in self.contacts()):
            if self.first_touch is None:
                self.first_touch = self.clock
            self.last_touch = self.clock
            self.touch_steps += 1


def run_case(project, xy):
    cube = next(o for o in project.data["scene"] if o["name"] == "cube")
    cube["pos"][:2] = xy
    project.save()
    with ObservedSession(Project.open(project.root)) as session:
        snapshots = []
        def images_only(name, depth=False):
            f = session.capture(name, depth=depth)
            # 真值留在验收器中。脚本只接收光学数据、拍摄时刻及相机标定。
            snapshots.append((f["time"],session.state()["objects"]["cube"][:2]))
            return {k:f[k] for k in ("name","time","bgr","depth","K","T_world_camera","T_camera_world")}

        methods = ("reset","wait","show_image","start_recording","stop_recording",
                   "trajectory","contacts","set_target")
        interface = SimpleNamespace(capture=images_only, **{k:getattr(session,k) for k in methods})
        with redirect_stdout(StringIO()):
            values = runpy.run_path(str(project.root/SCRIPT), init_globals={"arm":interface},
                                    run_name="__r2_vision_check__")
        assert len(snapshots)==2 and snapshots[0][0] < snapshots[1][0]
        measured = [[values["x"],values["y"]],[values["end_x"],values["end_y"]]]
        truth = [point for _,point in snapshots]
        errors = [1000*dist(a,b) for a,b in zip(measured,truth)]
        def delta(points):
            start,end = points
            return [1000*(start[0]-end[0]),1000*(end[1]-start[1])]
        observed, physical = delta(measured),delta(truth)
        assert max(errors) < TOL["center_error_mm"], (xy,errors)
        assert min(observed[0],physical[0]) > TOL["min_push_mm"], (xy,observed,physical)
        assert abs(observed[0]-physical[0]) < TOL["push_error_mm"]
        assert abs(physical[1]) < TOL["lateral_motion_mm"]
        assert values["touched"] and session.touch_steps > 0
        assert snapshots[0][0] < session.first_touch <= session.last_touch < snapshots[1][0]
        return dict(placed_xy_m=xy, capture_times_s=[t for t,_ in snapshots],
                    visual_xy_m=measured, simulated_xy_m=truth, center_errors_mm=errors,
                    visual_negative_x_push_mm=observed[0], simulated_negative_x_push_mm=physical[0],
                    visual_lateral_mm=observed[1], simulated_lateral_mm=physical[1],
                    left_pad_cube_contact_steps=session.touch_steps, first_contact_s=session.first_touch,
                    last_contact_s=session.last_touch)


def main():
    with TemporaryDirectory() as tmp:
        project = Project.open(ROOT/"examples/Arm500_R2").save_as(Path(tmp)/"R2")
        cases = [run_case(project,xy) for xy in STARTS_M]
    result = dict(script=SCRIPT, coordinate_unit="m", timestep_s=project.data["timestep"],
                  criteria=TOL, cases=cases)
    output = json.dumps(result,indent=2,allow_nan=False)
    (ROOT/"evidence/r2-vision.json").write_text(output+"\n",encoding="utf8")
    print(output)


if __name__ == "__main__":
    main()
