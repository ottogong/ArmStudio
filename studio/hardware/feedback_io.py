"""JSONL adapters for service events, observer snapshots and existing lab captures."""
import csv
import json
from math import radians
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from .. import encoder_history
from ..board_feedback import AXES, unique_fields
from .feedback import SOURCES, Trace, units


def _encoder_records(path):
    # Reuse the original reader's source, segment and validity checks. Ignore its
    # same-host-view delta: this file has no time-aligned command observations.
    for index, section in enumerate(encoder_history.read(path)):
        for row in section.rows:
            simulation = {name: item.sim for name, item in zip(AXES, row.axes) if item.sim is not None}
            observed = {name: item.observed for name, item in zip(AXES, row.axes) if item.observed is not None}
            yield dict(event="sample", host_s=row.host, clock="host_elapsed", timestamp=row.utc,
                       sim_s=row.sim, board_ms=row.board,
                       state=row.status, board_status=row.status, age_s=row.age, board_segment=section.board_segment,
                       measured_axes=AXES, model_sha256=section.model, measurement_source=section.source,
                       device_id="encoder", board_id=f"encoder-{index}", port=section.port,
                       simulation_deg=simulation, simulation_si={n: radians(q) for n, q in simulation.items()},
                       measured_deg=observed)


def _legacy_line(entry, index):
    """D2V15 desktop line.jsonl. t_s is a relative host time, never board time."""
    from .xh09 import XH09Driver
    from .xh09_geometry import plan_line
    from .xh09_protocol import FIRMWARE

    if entry.get("firmware") != FIRMWARE:
        raise ValueError("旧直线实验与当前协议版本不同")
    last = entry.get("last", {})
    ticket = entry.get("ticket")
    confirmed = (entry.get("confirmed") is True and entry.get("start_deg") == [0, 90]
                 and not entry.get("error") and last.get("reason") == "DONE" and last.get("phase") == "DONE"
                 and ticket and entry.get("initial", {}).get("ticket") == ticket == last.get("ticket"))
    params = dict(distance=entry["distance_mm"], angle=entry["angle_deg"], confirmed=bool(confirmed))
    plan = plan_line(params["distance"], params["angle"])
    previous = 0
    for point in entry["samples"]:
        i = point["index"]
        if (type(i) is not int or not previous <= i <= plan["frames"]
                or (point["j1"], point["j2"]) != plan["positions"][i]
                or (point["edges1"], point["edges2"]) != plan["counts"][i]):
            raise ValueError("旧直线记录的回执和轨迹不匹配")
        previous = i
        phase = point["phase"]
        data = dict(point, ticket=ticket, reason="DONE" if phase == "DONE" else "RUN")
        observation = XH09Driver.observation("test_line", params, data)
        yield dict(event="sample", host_s=point["t_s"], clock="host_elapsed", run_started=entry.get("at"),
                   connection_id=f"line-{index}", device_id="xh09", state="holding" if phase == "DONE" else "running",
                   action="test_line", params=params, telemetry=data, **observation)


def _records(path):
    with path.open("rb") as stream:
        before = os.fstat(stream.fileno())
        if before.st_size > 64 * 1024**2:
            raise ValueError("文件超过 64 MiB，请按实验分段")
        for index, line in enumerate(stream, start=1):
            if len(line) > encoder_history.MAX_LINE:
                raise ValueError(f"第 {index} 行过长")
            if not line.strip():
                continue
            try:
                row = json.loads(line, object_pairs_hook=unique_fields)
                if not isinstance(row, dict):
                    raise ValueError("每行需要一个对象")
                if row.get("event") == "encoder_observation":
                    yield from _encoder_records(path)
                    return
                if row.get("mode") == "line" and "samples" in row:
                    yield from _legacy_line(row, index)
                else:
                    yield row
            except (KeyError, TypeError, AttributeError, RecursionError, OverflowError, ValueError) as exc:
                raise ValueError(f"第 {index} 行记录无效 · {exc}") from exc
        after = os.fstat(stream.fileno())
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ValueError("日志正在更新，请结束录制后再打开")


def load_trace(path):
    try:
        return Trace(_records(Path(path)))
    except (KeyError, TypeError, AttributeError, RecursionError, OverflowError) as exc:
        raise ValueError(f"记录字段不完整 · {exc}") from exc


def _cell(value):
    if isinstance(value, str) and (value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n"))):
        return "'" + value
    return value


def _csv(stream, trace):
    writer = csv.writer(stream)
    metadata = ("timestamp", "host_s", "received_host_s", "sim_s", "board_ms", "age_s", "device_id",
                "is_mock", "connection_id", "motion_id", "action", "state", "measurement_source",
                "board_id", "board_segment", "model_sha256", "aligned", "sample_time_s")
    columns = [(source, metric) for source in SOURCES for metric in ("angle", "velocity", "acceleration")]
    suffix = dict(angle="", velocity="_s", acceleration="_s2")
    writer.writerow(["sample", "elapsed_s", *metadata, "phase", "joint", "position_unit",
                     *(f"{s}_{unit}{suffix[m]}" for unit in ("deg", "mm") for s, m in columns),
                     "pulses", "measured_minus_commanded_deg", "measured_minus_commanded_mm"])
    for axis in trace.joints or [""]:
        curves = [trace.values(s, axis, m, unit) for unit in ("deg", "mm") for s, m in columns]
        for i, frame in enumerate(trace.frames):
            values = [i, trace.times[i], *(frame.get(key) for key in metadata), frame["telemetry"].get("phase"),
                      axis, units(frame).get(axis), *(curve[i] for curve in curves), frame["pulses"].get(axis),
                      frame["error_deg"].get(axis), frame["error_mm"].get(axis)]
            writer.writerow(map(_cell, values))


def save_trace(path, trace):
    """Never overwrite an experiment or leave a partial export at the requested path."""
    dest = Path(path)
    suffix = dest.suffix.lower()
    if suffix not in (".jsonl", ".csv"):
        raise ValueError("请选择 .jsonl 或 .csv 文件")
    if dest.exists():
        raise ValueError("已存在同名文件，请使用新名称")
    encoding = "utf-8-sig" if suffix == ".csv" else "utf8"
    temp = NamedTemporaryFile(mode="w", newline="", encoding=encoding, dir=dest.parent, delete=False)
    stage = Path(temp.name)
    try:
        with temp:
            if suffix == ".csv":
                _csv(temp, trace)
            else:
                for frame in trace.frames:
                    temp.write(json.dumps(frame, ensure_ascii=False, allow_nan=False) + "\n")
        if os.name == "nt":
            stage.rename(dest)
        else:
            os.link(stage, dest)
    finally:
        stage.unlink(missing_ok=True)
