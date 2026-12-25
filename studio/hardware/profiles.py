"""可迁移的离线运动参数。既不探测设备，也不把规划设置写入固件。"""
from __future__ import annotations

import json
from math import isfinite
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import cartesian, profile_xh09


SCHEMA = "armstudio.motion-profile/v1"
CURVES = ("trapezoid", "quintic")

# 各字段的离线编辑范围。毫秒是 STEP 相邻上升沿间隔，ratio 是电机转数 / 输出轴转数。
RANGES = {
    "step_deg": (.001, 360), "microsteps": (1, 65536), "ratio": (.001, 100000),
    "short_ms": (.001, 60000), "long_ms": (.001, 60000),
    "accel_ms": (.001, 60000), "decel_ms": (.001, 60000),
    "threshold_deg": (0, 36000), "search_deg_s": (.001, 1e7), "average_deg_s": (0, 1e7),
}
GROUPS = {
    "hardware": ("step_deg", "microsteps", "ratio"),
    "planning": ("short_curve", "short_ms", "long_curve", "long_ms", "accel_ms", "decel_ms",
                 "threshold_deg", "search_deg_s"),
    "measured": ("average_deg_s",),
}


# Device-specific schema registrations. The legacy angular profile remains the default.
SCHEMAS = {cartesian.ID: cartesian}


def layout(device_id):
    schema = SCHEMAS.get(device_id)
    return (schema.GROUPS, schema.RANGES) if schema else (GROUPS, RANGES)


def default_profile(device_id, joints):
    """XH09 与同构虚拟台架使用实验参考值。其他设备使用可替换的示例值。"""
    names = list(joints)
    bench = profile_xh09.compatible(device_id, names)
    result = dict(schema=SCHEMA, device_id=device_id, joints={})
    schema = SCHEMAS.get(device_id)
    for name in names:
        if schema:
            result["joints"][name] = schema.parameters(name)
            continue
        integrated = device_id in ("xh09_u3", "xh09_u3_v2") and name in ("J1", "J2")
        if bench or integrated:
            hardware, short, long, search = profile_xh09.parameters(name)
            if integrated:
                short, long, search = 4., 2.5, 90 / 13.125
        else:
            hardware = dict(step_deg=1.8, microsteps=1, ratio=1.)
            short, long, search = 20., 10., 10.
        planning = dict(short_curve="trapezoid", short_ms=short, long_curve="quintic", long_ms=long,
                        threshold_deg=20., search_deg_s=search, accel_ms=200., decel_ms=200.)
        if integrated:
            planning.update(accel_ms=1000., decel_ms=1000.)
        if device_id in ("xh09_wg2", "xh09_u3", "xh09_u3_v2") and name == "J3":
            # Equivalent output increment. This offline preview never sends an interval.
            hardware = dict(step_deg=360/4096, microsteps=1, ratio=1.)
            planning.update(short_ms=2., long_ms=2., long_curve="trapezoid",
                            search_deg_s=360/4096/.002)
        result["joints"][name] = dict(hardware=hardware, planning=planning, measured=dict(average_deg_s=None))
    validate_profile(result, device_id, names)
    return result


def pulses_per_turn(hardware):
    return 360 / hardware["step_deg"] * hardware["microsteps"] * hardware["ratio"]


def _name(value):
    return isinstance(value, str) and value.strip() and len(value) <= 128 and value.isprintable()


def _keys(value, keys, label):
    if not isinstance(value, dict) or set(value) != set(keys):
        raise ValueError(f"{label} 字段不完整或包含未识别项")


def validate_profile(profile, device_id=None, joints=None):
    """拒绝未知字段及混用设备。失败时原对象保持不变。"""
    _keys(profile, ("schema", "device_id", "joints"), "配置")
    if profile["schema"] != SCHEMA or not _name(profile["device_id"]):
        raise ValueError("需要有效的 ArmStudio 运动配置 v1")
    if device_id is not None and profile["device_id"] != device_id:
        raise ValueError("配置与所选设备不匹配")
    entries = profile["joints"]
    if not isinstance(entries, dict) or not entries or not all(map(_name, entries)):
        raise ValueError("至少需要一个具名关节")
    if joints is not None and sorted(entries) != sorted(joints):
        raise ValueError("关节名称与所选设备不匹配")
    groups, ranges = layout(profile["device_id"])
    for axis, entry in entries.items():
        _keys(entry, groups, axis)
        for group, keys in groups.items():
            _keys(entry[group], keys, f"{axis} / {group}")
            for field, value in entry[group].items():
                if field.endswith("_curve"):
                    if value not in CURVES:
                        raise ValueError(f"{axis} / {field} 仅支持梯形或五次曲线")
                    continue
                if field == "average_deg_s" and value is None:
                    continue
                low, high = ranges[field]
                if field == "microsteps" and type(value) is not int:
                    raise ValueError("细分必须是正整数")
                if type(value) not in (float, int) or not low <= value <= high or not isfinite(value):
                    raise ValueError(f"{axis} / {field} 需要 {low:g}～{high:g} 内的数值")


def _unique(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("配置有重名字段")
    return fields


def load_profile(path, device_id=None, joints=None):
    with Path(path).open(encoding="utf-8-sig") as src:
        data = src.read(1_048_577)
    if len(data) > 1_048_576:
        raise ValueError("配置文件过大")
    profile = json.loads(data, object_pairs_hook=_unique)
    validate_profile(profile, device_id, joints)
    return profile


def save_profile(path, profile):
    validate_profile(profile)
    dest = Path(path)
    temp = NamedTemporaryFile("w", encoding="utf-8", dir=dest.parent, delete=False)
    try:
        with temp:
            json.dump(profile, temp, allow_nan=False, ensure_ascii=False, indent=2)
            temp.write("\n")
        Path(temp.name).replace(dest)
    finally:
        Path(temp.name).unlink(missing_ok=True)
