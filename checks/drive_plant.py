"""离线 MuJoCo 验收。在 V2 和直角台上核对物理、时序、可重复性和原会话隔离。"""
from hashlib import sha256
import json
from math import ceil, isclose
from pathlib import Path
import sys

import mujoco as mj
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio import drivelab
from studio.control import Session
from studio.drivelab.plant import simulate
from studio.drivelab.signals import reference
from studio.headless import open_project


def signature(session):
    engine = session.engine
    m, d = engine.model, engine.data
    spec = mj.mjtState.mjSTATE_INTEGRATION
    state = np.empty(mj.mj_stateSize(m, spec))
    mj.mj_getState(m, d, state, spec)
    digest = sha256(state.tobytes())
    for values in (m.actuator_gainprm, m.actuator_biasprm, m.actuator_forcerange,
                   m.dof_damping, m.dof_armature, d.qacc, d.qfrc_applied, d.ctrl):
        digest.update(values.tobytes())
    root = session.project.root
    for p in (root / "project.json", root / session.project.data["robot"]):
        digest.update(p.read_bytes())
    digest.update(json.dumps(session.project.data, sort_keys=True).encode())
    return digest.hexdigest(), session.clock, session.status, session.command_timestamp


def first_step(session):
    """X 的串联滑台等效质量 .38+.17+.08 kg。仿真沿 X 不受重力和接触。"""
    info = drivelab.inspect(session)[0]
    assert info["name"] == "X" and info["start"] == 0
    cfg = dict(drivelab.defaults(info), kp=1000., ki=0., kd=0., amplitude=.01, profile="step",
               duration=.06, settle=0., quantum=0., play=0., backlash=0., sensor_delay=0.,
               control_delay=0., noise=0., static_friction=0., kinetic_friction=0.)
    h = session.dt

    def trace(mode="nonideal", **overrides):
        params = dict(cfg, **overrides)
        return simulate(session, params, reference(params, h, 0.), mode)

    m = .38 + .17 + .08
    native_b = 66.
    u = .01 * cfg["kp"]
    load = h / (m + h * native_b)
    motor = h / cfg["inertia"]
    slope = cfg["stiffness"] * h + cfg["damping"]
    direct = trace("dynamic")
    assert isclose(direct["velocity"][1], u * load, rel_tol=1e-10)
    assert isclose(direct["position"][1], h * u * load, rel_tol=1e-10)
    drive = trace()
    force = slope * motor * u / (1. + slope * (motor + load))
    assert isclose(drive["transmitted"][1], force, rel_tol=1e-10)
    assert isclose(drive["velocity"][1], force * load, rel_tol=1e-10)
    # Sum of motor and load momentum accounts for actuator and native damping.
    vm = drive["motor"][1] / h
    vl = drive["velocity"][1]
    assert isclose(cfg["inertia"]*vm + m*vl, h*(u - native_b*vl), rel_tol=1e-10)
    assert trace(inertia=.2)["velocity"][1] < vl
    assert trace(stiffness=1000.)["velocity"][1] < vl
    assert trace(damping=8.)["velocity"][1] > vl
    for p in (dict(backlash=.004), dict(play=.004), dict(backlash=.003, play=.001)):
        with_gap = trace(**p)
        assert with_gap["motor"][1] > 0 and with_gap["transmitted"][1] == 0
        assert with_gap["position"][1] == 0 and max(with_gap["position"]) > 0
    stick = trace(static_friction=100., kinetic_friction=.3)
    assert max(map(abs, stick["position"])) < 1e-12
    slide = trace(static_friction=.45, kinetic_friction=.3)
    assert slide["friction"][1] == -.3 and 0. < slide["velocity"][1] < vl
    anti = trace(kp=0., ki=100000., effort_limit=.05)
    assert max(map(abs, anti["integral"])) <= .05 and max(anti["effort"]) == .05
    assert any(anti["saturation"])
    ff = trace(kp=0., ff_velocity=2., ff_acceleration=.01, profile="smooth")
    shape = reference(dict(cfg, profile="smooth"), h, 0.)
    expected = 2*np.array(shape["velocity"]) + .01*np.array(shape["acceleration"])
    np.testing.assert_allclose(ff["effort"], expected, atol=1e-12)
    fine = trace(quantum=.003)
    assert isclose(fine["command"][1], .009, abs_tol=1e-15)
    assert not any(trace(quantum=.03)["position"])
    for samples in (0., 1., 1.5, 3.):
        lag = ceil(samples)
        delayed = trace(sensor_delay=samples*h, control_delay=samples*h, zero=.0002)
        assert delayed["effort"][:lag+1] == [0.] * (lag+1)
        assert isclose(delayed["effort"][lag+1], 9.8)
        assert delayed["position"][:lag+1] == [0.] * (lag+1)
        assert delayed["position"][lag+1] > 0
        for k, reading in enumerate(delayed["measured"]):
            assert isclose(reading, delayed["motor"][max(0, k-lag)] + .0002, abs_tol=1e-15)
            # Right-end target, preceding encoder sample and explicit FIFO.
            if k > lag:
                value = (delayed["command"][k-lag] - delayed["measured"][k-lag-1]) * cfg["kp"]
                assert isclose(delayed["effort"][k], value, abs_tol=1e-12)
    noisy = trace(noise=.0001, sensor_delay=2*h)
    assert noisy == trace(noise=.0001, sensor_delay=2*h)
    assert noisy["measured"][0] == noisy["measured"][1] == noisy["measured"][2]
    assert noisy["measured"] != trace(noise=.0001, sensor_delay=2*h, seed=123)["measured"]
    return dict(direct_velocity_m_s=direct["velocity"][1], elastic_velocity_m_s=vl,
                transmitted_n=force, checked_delay_ticks=[0, 1, 1.5, 3])


def isolation(session):
    before = signature(session)
    result = {}
    for info in drivelab.inspect(session):
        params = drivelab.defaults(info)
        data = drivelab.compare(session, params)
        json.dumps(data, allow_nan=False)
        modes, ref = data["modes"], data["reference"]
        for case in modes.values():
            for column in case["trace"].values():
                assert len(column) == len(ref["t"]) and np.isfinite(column).all()
        assert modes["kinematic"]["trace"]["position"] == ref["target"]
        assert modes["dynamic"]["trace"]["effort"] == modes["dynamic"]["trace"]["transmitted"]
        real = modes["nonideal"]["trace"]
        assert max(map(abs, real["effort"])) <= params["effort_limit"]
        assert not any(real["saturation"])
        result[info["name"]] = {mode: case["metrics"]["rmse"] for mode, case in modes.items()}
        assert result[info["name"]]["dynamic"] > 0 and result[info["name"]]["nonideal"] > 0
        ticks = 0

        def cancel():
            nonlocal ticks
            ticks += 1
            return ticks >= 8

        try:
            simulate(session, params, ref, "nonideal", cancel=cancel)
        except InterruptedError:
            assert ticks == 8
        else:
            raise AssertionError("未响应取消")
        assert signature(session) == before
    return result


def main():
    table = ROOT / "examples/VirtualCartesian"
    with open_project(table) as arm:
        before = signature(arm)
        analytic = first_step(arm)
        assert signature(arm) == before
        linear = isolation(arm)
        arm.reset(positions={"X": .16})
        info = drivelab.inspect(arm)[0]
        cfg = dict(drivelab.defaults(info), amplitude=-.02, profile="reverse")
        tr = drivelab.compare(arm, cfg, modes=("nonideal",))["modes"]["nonideal"]["trace"]
        assert min(tr["velocity"]) < 0 < max(tr["velocity"])
        assert min(tr["transmitted"]) < 0 < max(tr["transmitted"])
    with Session.load(ROOT / "examples/V2_J1_J2", render=False) as arm:
        old = arm.transmission()
        assert old["enabled"]
        rotary = isolation(arm)
        info = drivelab.inspect(arm)[0]
        cfg = dict(drivelab.defaults(info), profile="step", duration=.04, settle=0.)
        step = drivelab.compare(arm, cfg)
        for name in ("dynamic", "nonideal"):
            trace = step["modes"][name]["trace"]
            assert max(map(abs, trace["effort"])) <= old["J1"]["torque_nm"]
            assert any(trace["saturation"])
        # A moving template carries nonzero velocities, servo profile memory
        # and an active target on the other axis.
        arm.set_target("J2", 1.9)
        for _ in range(50):
            arm.step()
        previous = signature(arm)
        info = drivelab.inspect(arm)[0]
        moving = drivelab.compare(arm, cfg)
        assert moving["reference"]["target"][0] == info["start"]
        assert previous == signature(arm)
        assert arm.transmission() == old
    print(json.dumps(dict(analytic=analytic, rmse_si=rotary | linear, isolated=True,
                          cancellation=True, native_limits=True), indent=2))


if __name__ == "__main__":
    main()
