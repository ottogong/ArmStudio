"""Single output axis. SI values are stored without rounding or display conversions."""
from copy import deepcopy
from math import ceil, isfinite


MODES = ("kinematic", "dynamic", "nonideal")
PROFILES = ("step", "smooth", "reverse", "chirp")
SHAPERS = ("none", "ZV", "ZVD")
ORIGINS = ("theory", "estimate", "measured")
LIMIT = 100001
FIELDS = {
    "amplitude": (-100., 100., "rad", "m"),
    "duration": (.01, 60., "s", "s"),
    "settle": (0., 60., "s", "s"),
    "frequency": (.1, 1000., "Hz", "Hz"),
    "damping_ratio": (0., .95, "1", "1"),
    "start_hz": (.01, 1000., "Hz", "Hz"),
    "end_hz": (.01, 1000., "Hz", "Hz"),
    "kp": (0., 1e6, "N·m/rad", "N/m"),
    "ki": (0., 1e6, "N·m/(rad·s)", "N/(m·s)"),
    "kd": (0., 1e5, "N·m·s/rad", "N·s/m"),
    "ff_velocity": (-1e5, 1e5, "N·m·s/rad", "N·s/m"),
    "ff_acceleration": (-1e4, 1e4, "kg·m²", "kg"),
    "backlash": (0., 1., "rad", "m"),
    "play": (0., 1., "rad", "m"),
    "stiffness": (1e-4, 1e7, "N·m/rad", "N/m"),
    "damping": (0., 1e5, "N·m·s/rad", "N·s/m"),
    "static_friction": (0., 1e4, "N·m", "N"),
    "kinetic_friction": (0., 1e4, "N·m", "N"),
    "inertia": (1e-6, 1e4, "kg·m²", "kg"),
    "quantum": (0., 1., "rad", "m"),
    "effort_limit": (1e-6, 1e5, "N·m", "N"),
    "noise": (0., 1., "rad", "m"),
    "sensor_delay": (0., 5., "s", "s"),
    "zero": (-10., 10., "rad", "m"),
    "control_delay": (0., 5., "s", "s"),
}
_BASE = dict(duration=.8, settle=1.2, frequency=6., damping_ratio=.05, start_hz=.5, end_hz=10.,
             kp=30., ki=0., kd=.2, ff_velocity=0., ff_acceleration=0., backlash=.004, play=.001,
             stiffness=80., damping=.12, static_friction=.03, kinetic_friction=.02, inertia=.002,
             quantum=.0009, effort_limit=2., noise=.0002, sensor_delay=.002, control_delay=.002,
             zero=0.)
_LINEAR = dict(kp=1200., kd=5., stiffness=4000., damping=5., inertia=.04, effort_limit=25.,
               backlash=.00025, play=.0001, static_friction=.45, kinetic_friction=.3,
               quantum=.00005, noise=.00001)


def defaults(info):
    linear = info["kind"] == "slide"
    a, b = info["maximum"] - info["start"], info["start"] - info["minimum"]
    amplitude = min(.03 if linear else .18, .8 * max(a, b))
    config = dict(_BASE, axis=info["name"], kind=info["kind"], seed=12345,
                  amplitude=amplitude if a >= b else -amplitude, profile="smooth", shaper="none",
                  sources={k:"estimate" for k in FIELDS}, note="")
    if linear:
        config.update(_LINEAR)
    for key in ("amplitude", "duration", "settle", "start_hz", "end_hz"):
        config["sources"][key] = "theory"
    return config


def validate(cfg, info=None):
    if not isinstance(cfg, dict):
        raise ValueError("传动配置须为字典")
    cfg = deepcopy(cfg)
    expected = set(FIELDS) | {"axis", "kind", "seed", "profile", "shaper", "sources", "note"}
    if cfg.keys() != expected:
        raise ValueError("请检查配置字段 " + ", ".join(sorted(map(str, expected ^ cfg.keys()))))
    if not isinstance(cfg["axis"], str) or not cfg["axis"].strip():
        raise ValueError("请选择关节")
    if type(cfg["seed"]) is not int or not 0 <= cfg["seed"] < 2**32:
        raise ValueError("seed 需要 0 至 4294967295 的整数")
    if not isinstance(cfg["note"], str) or len(cfg["note"]) > 8192:
        raise ValueError("备注最多 8192 个字符")
    for key, options in (("profile", PROFILES), ("shaper", SHAPERS), ("kind", ("hinge", "slide"))):
        if cfg[key] not in options:
            raise ValueError(f"{key} 仅支持 {', '.join(options)}")
    sources = cfg["sources"]
    if not isinstance(sources, dict) or sources.keys() != FIELDS.keys():
        raise ValueError("所有数值字段均需标明来源")
    for key, (lo, hi, *_units) in FIELDS.items():
        value = cfg[key]
        if type(value) not in (float, int) or not lo <= value <= hi or not isfinite(value):
            raise ValueError(f"{key} 需要在 [{lo:g}, {hi:g}] 范围内的有限数值")
        if sources[key] not in ORIGINS:
            raise ValueError(f"{key} 的来源应为 theory / estimate / measured")
        cfg[key] = float(value)
    if not cfg["amplitude"]:
        raise ValueError("激励振幅不能为零")
    if cfg["kinetic_friction"] > cfg["static_friction"]:
        raise ValueError("动摩擦不能超过最大静摩擦")
    if cfg["profile"] == "chirp" and cfg["start_hz"] >= cfg["end_hz"]:
        raise ValueError("扫频终点须高于起点")
    if info is not None:
        if (cfg["axis"],cfg["kind"]) != (info["name"],info["kind"]):
            raise ValueError("传动配置的轴名称或类型与模型不符")
        dt = info["dt"]
        if cfg["duration"] < 2*dt or ceil((cfg["duration"]+cfg["settle"])/dt) >= LIMIT:
            raise ValueError("运动应至少有两个物理步，整段最多 100000 步")
        if (cfg["profile"] == "chirp" and cfg["end_hz"] >= .5/dt
                or cfg["shaper"] != "none" and cfg["frequency"] >= .5/dt):
            raise ValueError(f"扫频与整形频率须低于当前采样率的一半 {0.5/dt:g} Hz")
        for d in ((-1, 1) if cfg["profile"] == "chirp" else (1,)):
            value = info["start"] + d*cfg["amplitude"]
            if not info["minimum"] <= value <= info["maximum"]:
                raise ValueError(f"目标 {value:g} 超出 {info['name']} 范围 "
                                 f"[{info['minimum']:g}, {info['maximum']:g}]。扫频需双向空间。")
    return cfg
