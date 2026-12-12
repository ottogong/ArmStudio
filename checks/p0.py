"""P0: a position-driven slide pushes a free box; render the final sensor frame."""
import json
import platform
import struct
import zlib
from pathlib import Path

import mujoco as mj
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
MODEL = """<mujoco model="p0"><compiler angle="radian"/>
<option timestep="0.002" integrator="implicitfast"/>
<worldbody>
<light pos="0 -1 1" dir="0 1 -1"/>
<geom type="plane" size=".3 .2 .01" rgba=".2 .26 .30 1"/>
<body name="carriage" pos="-.09 0 .026"><joint name="slider" type="slide" axis="1 0 0" range="0 .18" damping="1"/>
<geom name="shoe" type="box" size=".012 .022 .016" mass=".15" rgba=".2 .8 .75 1"/></body>
<body name="block" pos="0 0 .025"><freejoint/><geom name="cube" type="box" size=".025 .025 .025" mass=".06" rgba=".96 .59 .17 1"/></body>
</worldbody><actuator><position joint="slider" kp="200" kv="8" forcerange="-8 8"/></actuator></mujoco>"""


def save_png(path, rgb):
    height, width, _ = rgb.shape

    def chunk(name, payload):
        return (struct.pack(">I", len(payload)) + name + payload +
                struct.pack(">I", zlib.crc32(name + payload)))
    rows = b"".join(b"\0" + row.tobytes() for row in rgb)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) +
                     chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def main():
    out = ROOT / "evidence"
    model = mj.MjModel.from_xml_string(MODEL)
    data = mj.MjData(model)
    mj.mj_forward(model, data)
    initial = data.body("block").xpos.copy()
    contacted = False
    for k in range(1250):
        data.ctrl[0] = .15 * min(1, k / 950)
        mj.mj_step(model, data)
        contacted |= any({model.geom(c.geom1).name, model.geom(c.geom2).name} == {"shoe", "cube"} for c in data.contact)
    # 单独检查空载回撤的稳态精度；接触推动时存在合理静差。
    data.ctrl[0] = .10
    for _ in range(500):
        mj.mj_step(model, data)
    delta = data.body("block").xpos - initial
    camera = mj.MjvCamera()
    camera.lookat[:] = [.02, 0, .012]
    camera.distance, camera.elevation, camera.azimuth = .64, -27, 105
    with mj.Renderer(model, 360, 600) as renderer:
        renderer.update_scene(data, camera=camera)
        rgb = renderer.render()
    assert contacted and delta[0] > .010 and abs(data.qpos[0] - .10) < .001
    assert rgb.std() > 5
    save_png(out / "p0-frame.png", rgb)
    results = dict(os=platform.platform(), python=platform.python_version(), mujoco=mj.__version__,
                   time=data.time, slider_m=float(data.qpos[0]), actual_contact=bool(contacted),
                   block_displacement_m=delta.tolist(), rgb_std=float(rgb.std()))
    (out / "p0.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()

