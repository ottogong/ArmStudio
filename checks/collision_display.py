"""核对主视口碰撞配色、目标轮廓、覆盖顺序与旋转小齿轮的拾取。"""
import argparse
import json
from pathlib import Path
import sys

import cv2
import numpy as np

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
from studio.control import Session


def run(report):
    proof, panels = {}, []
    for project in ("bench", "Arm500_R2", "V2_J1_J2"):
        with Session.load(APP/"examples"/project) as s:
            e = s.engine
            s.wait(.06)
            look, _ = e.framing()
            camera = (550, 345, 90, -64, .5 if project == "bench" else 1.15, look)
            regular = e.render(*camera, axes=False, trail=False)
            pixels = e.render(*camera, collision=True, axes=False, trail=False)
            r, g, b = pixels.astype(int).transpose(2, 0, 1)
            stats = dict(table=int(((r > 85) & (r < 180) & (abs(r-b) < 28)).sum()),
                         robot=int(((b-r > 70) & (b-g > 46)).sum()),
                         contact=int(((r > 210) & (r-g > 50) & (g-b > 45)).sum()),
                         outline=int(((r > 225) & (g > 225) & (b > 225)).sum()))
            assert stats["table"] > 10000 and stats["robot"] > 500, stats
            assert np.any(regular != pixels)
            if project != "V2_J1_J2":
                assert stats["outline"] > 60 and stats["contact"] > 60, stats
                # A line gives a visual reference, not a false physical surface.
                for collision, name in ((True, "table"), (False, "goal")):
                    e.render(*camera, collision=collision, axes=False, trail=False)
                    frame = e.pick_frame(None, collision)
                    pos = e.data.geom_xpos[e.model.geom("goal").id]
                    picked = frame.hit(*frame.project(pos))
                    assert picked.geom_name == name, picked
            else:
                assert not stats["contact"] and not stats["outline"]
                overlay_sizes = []
                e.viewport_overlay = lambda scene, opt: overlay_sizes.append(
                    (scene.ngeom, bool(opt.geomgroup[3])))
                e.render(*camera, collision=True, axes=False, trail=False)
                assert len(overlay_sizes) == 1 and overlay_sizes[0][1]
                e.viewport_overlay = None
            np.testing.assert_array_equal(e.render(*camera, axes=False, trail=False), regular)
            proof[project] = stats
            panels.append(pixels)
    with Session.load(APP/"examples/V2_J1_J2") as s:
        s.set_target("J1", np.radians(55))
        s.set_target("J2", np.radians(65))
        s.wait(.6)
        e = s.engine
        proof["picked"] = []
        for n, angle in (("J1", -89), ("J2", 89)):
            name = n + "_pinion_index_visual"
            g = e.model.geom(name).id
            pos = e.data.geom_xpos[g].copy()
            e.render(480, 320, 90, angle, .07, pos, axes=False, trail=False)
            frame = e.pick_frame(None, False)
            # Picking is tied to the displayed sample, not a later simulation step.
            s.wait(.08)
            hit = frame.hit(*frame.project(pos))
            assert hit.geom_name == name and np.linalg.norm(frame.world(hit)-pos) < .00011, hit
            proof["picked"].append(hit.geom_name)
    if report:
        report.parent.mkdir(parents=True, exist_ok=True)
        cv2.imencode(".png", np.hstack(panels)[:, :, ::-1])[1].tofile(report.with_suffix(".png"))
        report.write_text(json.dumps(proof, indent=2)+"\n", encoding="utf8")
    return proof


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path)
    print(json.dumps(run(parser.parse_args().report), indent=2))
