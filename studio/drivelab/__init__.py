"""Independent drive studies. Imported by the workbench and by headless experiment workers."""
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
import csv
import json
import math
from time import perf_counter

from .. import __version__
from ..project import atomic_write
from .config import FIELDS, MODES, ORIGINS, PROFILES, SHAPERS, LIMIT, defaults, validate

SCHEMA = "armstudio.drive/1"


@contextmanager
def _model(project):
    from ..control import Session
    if isinstance(project, Session):
        yield project
    else:
        from ..headless import open_project
        with open_project(project) as session:
            yield session


def _axes(session):
    engine = session.engine
    return [dict(name=name, kind=joint.kind, minimum=joint.minimum, maximum=joint.maximum,
                 start=float(engine.data.qpos[joint.q]), dt=session.dt)
            for name, joint in engine._joints.items()
            if joint.actuator is not None and name not in engine._coupling]


def inspect(project):
    """Selectable scalar position drives in a saved model or existing local session."""
    with _model(project) as session:
        return _axes(session)


def _identity(session, info):
    import mujoco
    h = sha256()
    for key, contents in sorted(session.engine._recording_files.items()):
        h.update(key.encode("utf-8")+b"\0")
        h.update(sha256(contents).digest())
    return dict(name=session.project.data.get("name", ""), axis=info, sha256=h.hexdigest(),
                initial_qpos=session.engine.data.qpos.tolist(), initial_qvel=session.engine.data.qvel.tolist(),
                mujoco=mujoco.__version__, dt=info["dt"])


def compare(project, cfg, *, cancel=None, modes=MODES):
    """Run independent experiments at the source timestep. Never advance the caller's clock."""
    from .plant import simulate
    from .signals import analyze, reference

    modes = tuple(modes)
    if not modes or len(set(modes)) != len(modes) or any(m not in MODES for m in modes):
        raise ValueError("请选择需要对比的不同传动模式")
    cfg = validate(cfg)
    if cancel and cancel():
        raise InterruptedError("实验已停止")
    with _model(project) as session:
        axis = next((a for a in _axes(session) if a["name"] == cfg["axis"]), None)
        if not axis:
            raise ValueError("所选关节没有可用的独立位置驱动")
        cfg = validate(cfg, axis)
        ref = reference(cfg, axis["dt"], axis["start"])
        if len(ref["t"]) > LIMIT:
            raise ValueError("输入整形后总长度超过 100000 步，请缩短时间")
        model = _identity(session, axis)
        results = {}
        for mode in modes:
            if cancel and cancel():
                raise InterruptedError("实验已停止")
            began = perf_counter()
            trace = simulate(session, cfg, ref, mode, cancel=cancel)
            if cancel and cancel():
                raise InterruptedError("实验已停止")
            analysis = analyze(ref, trace)
            analysis["metrics"].update(peak_effort=max(map(abs,trace["effort"])),
                                       duration_s=ref["t"][-1])
            results[mode] = dict(trace=trace, **analysis, elapsed_s=perf_counter()-began)
        return dict(schema=SCHEMA, version=__version__, model=model, config=cfg,
                    reference=ref, modes=results)


def save_config(path, cfg):
    """Write only the settings and their provenance, no model or measured data."""
    data = dict(schema=SCHEMA, config=validate(cfg))
    atomic_write(Path(path), json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2).encode())
    return Path(path)


def load_config(path):
    cfg = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(cfg, dict) or cfg.get("schema") != SCHEMA:
        raise ValueError("无法识别传动实验配置版本")
    return validate(cfg.get("config"))


def identify_csv(path):
    """Identify one ring-down signal from a CSV with columns t (s) and position (rad or m)."""
    from .signals import identify
    t, x = [], []
    with Path(path).open(newline="", encoding="utf-8-sig") as stream:
        reader = csv.DictReader(stream)
        if not {"t", "position"}.issubset(reader.fieldnames or ()):
            raise ValueError("CSV 需要 t 和 position 列")
        for row in reader:
            if len(t) >= LIMIT:
                raise ValueError("CSV 最多 100001 个采样点")
            try:
                a, b = float(row["t"]), float(row["position"])
                if not (math.isfinite(a) and math.isfinite(b)):
                    raise ValueError
            except (TypeError, ValueError) as error:
                raise ValueError(f"第 {reader.line_num} 行需要有限的时间和位置") from error
            t.append(a)
            x.append(b)
    return identify(t, x)


def save(folder, result):
    from .report import export
    return export(Path(folder), result)
