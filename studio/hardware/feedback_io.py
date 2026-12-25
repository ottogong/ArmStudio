"""JSONL adapters for service events, observer snapshots and existing lab captures."""
import csv
from datetime import datetime
import json
from math import radians
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

from .. import encoder_history
from ..board_feedback import AXES, unique_fields
from . import d2f_model
from .d2f_protocol import ELBOW_GOALS, GOALS
from .feedback import BOARD_CLOCK, SOURCES, Trace, expand_d2f7, units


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


class _FeedbackRuns:
    """Standalone XH09_Feedback JSONL. Only a reply is a new observation.

    The desktop logger writes one file for many connections. Its wall clock
    labels are kept, but as with line.jsonl each motion gets its own time base.
    No derivatives or interpolation across these boundaries.
    """

    def __init__(self):
        self.run = None

    def read(self, row, index):
        key = row["firmware"], row["port"], row["mode"]
        firmware, port, mode = key
        if firmware not in ("D2F1", "D2F2", "D2F3"):
            raise ValueError("不支持的 XH09 反馈版本")
        event = row["event"]
        if event != "reply":
            # Start records contain the *preceding* pose. A terminal marker
            # repeats the last reply or contains an invalid fault snapshot.
            self.run = key if event == "start" else None
            self.motion = f"feedback-{index}"
            self.previous = None
            return
        if mode == "LOCK":
            return
        if (key != self.run or mode not in GOALS or mode in ELBOW_GOALS or
                firmware == "D2F1" and mode not in ("PROBE", "RAMP", "QUINT")):
            raise ValueError("反馈记录缺少对应的本次启动事件")
        data = dict(row["status"], firmware=firmware)
        if firmware == "D2F1":
            data.update(group=0, remaining_ms=0)
        phase, ticket, group = data["phase"], data["ticket"], data["group"]
        phases = ("SETTLE", "OUT", "WAIT_OUT", "BACK", "WAIT_BACK", "DONE")
        done = phase == "DONE"
        if (not d2f_model.valid_sample(data) or data["mode"] != mode or phase not in phases
                or data["reason"] != ("DONE" if done else "RUN")
                or not re.fullmatch("[a-f0-9]{8}", ticket) or ticket == "00000000"
                or group not in (0, 1) or data["enabled"] != int(group or not done)
                or data["trim_out"] or data["trim_back"] or type(data["steps"]) is not int
                or not 0 <= data["steps"] <= GOALS[mode]
                or phase in ("SETTLE", "WAIT_BACK", "DONE") and data["steps"] != 0
                or phase == "WAIT_OUT" and data["steps"] != GOALS[mode]):
            raise ValueError("反馈记录的角度、脉冲或状态无效")
        data.update(holding=bool(group), enabled=3 if data["enabled"] else 0)
        at = datetime.fromisoformat(row["at"])
        previous = self.previous
        if previous is None:
            self.origin = at
        else:
            if data == previous:
                return
            if (at < self.at or data["seq"] <= previous["seq"]
                    or any(data[k] != previous[k] for k in ("ticket", "group", "errors"))
                    or phases.index(phase) < phases.index(previous["phase"])
                    or phase == "OUT" and data["steps"] < previous["steps"]
                    or previous["phase"] == phase == "BACK" and data["steps"] > previous["steps"]):
                raise ValueError("反馈记录的序号、时刻或动作不连续")
        self.previous, self.at = data, at
        state = ("holding" if group else "connected") if done else "running"
        yield dict(event="sample", host_s=(at-self.origin).total_seconds(), clock="host_elapsed",
                   timestamp=row["at"], connection_id=self.motion, motion_id=self.motion,
                   device_id=d2f_model.ID, is_mock=False, port=port, state=state,
                   action=d2f_model.ACTION, params={"confirmed": True}, telemetry=data)


def _records(path):
    feedback = _FeedbackRuns()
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
                elif str(row.get("firmware", "")).startswith("D2F") and "at" in row:
                    yield from feedback.read(row, index)
                else:
                    yield row
            except (KeyError, TypeError, AttributeError, RecursionError, OverflowError, ValueError) as exc:
                raise ValueError(f"第 {index} 行记录无效 · {exc}") from exc
        after = os.fstat(stream.fileno())
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ValueError("日志正在更新，请结束录制后再打开")


def load_trace(path):
    try:
        return Trace(expand_d2f7(_records(Path(path))))
    except (KeyError, TypeError, AttributeError, RecursionError, OverflowError) as exc:
        raise ValueError(f"记录字段不完整 · {exc}") from exc


def _cell(value):
    if isinstance(value, str) and (value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n"))):
        return "'" + value
    return value


_SENSOR_FIELDS = ("firmware", "mode", "seq", "age_ms", "errors", "retries")
_SENSOR_COLUMNS = (*(f"sensor_{k}" for k in _SENSOR_FIELDS), "sensor_port", "sensor_raw_deg",
                   "j2_raw_drift_deg", "j1_peak_deg", "j1_out_deviation_deg", "j1_held_return_deg",
                   "j1_released_return_deg", "j1_pull_in_deg")
_ELBOW_COLUMNS = ("j1_raw_drift_deg", "j2_peak_deg", "j2_out_deviation_deg", "j2_held_return_deg",
                  "j2_released_return_deg", "j2_pull_in_deg", "j2_sensor_sign")
_BOARD_FIELDS = ("board_us", "seq", "ticket", "mode", "steps", "raw5", "raw6",
                 "j1_error", "j2_error", "sample_gap")


def _board_cells(frame, axis):
    if frame.get("clock") != BOARD_CLOCK:
        return [None] * (len(_BOARD_FIELDS) + 1)
    data = frame["telemetry"]
    measured, commanded = frame["measured_deg"].get(axis), frame["commanded_deg"].get(axis)
    # The net step count and the encoder reads are close, not synchronous.
    approximate = measured-commanded if measured is not None and commanded is not None else None
    return [*(data.get(k) for k in _BOARD_FIELDS), approximate]


def _sensor_cells(frame, axis, elbow):
    # Use normalized data as the validity gate, never fall back to stale raw packets.
    raw = frame.get("sensor_deg", {}).get(axis)
    if raw is None:
        return [None]*(len(_SENSOR_COLUMNS) + (len(_ELBOW_COLUMNS) if elbow else 0))
    data = frame["telemetry"]
    row = [data.get(k) for k in _SENSOR_FIELDS]
    row.extend(("J5" if axis == "J1" else "J6", raw))
    # Physical channels are fixed, while the board's result and drift fields
    # refer to the moving and stationary joint respectively.
    mode = data.get("mode")
    moving = None
    if (mode in ELBOW_GOALS and frame["device_id"] == d2f_model.ELBOW_ID
            and data["firmware"] in d2f_model.ELBOW_FIRMWARES):
        moving = "J2"
    elif mode in GOALS and mode not in ELBOW_GOALS and frame["device_id"] == d2f_model.ID:
        moving = "J1"
    for joint in (("J1", "J2") if elbow else ("J1",)):
        row.append(data["drift"] if moving == joint and axis != joint else None)
        result = d2f_model.result_values(data) if moving == joint and axis == joint else {}
        if mode == "LOCK" and data["phase"] == "HELD" and joint == axis == "J1":
            result = {"unheld": data.get("unheld")}
        row.extend(result.get(k) for k in ("peak", "deviation", "final", "released", "unheld"))
    if elbow:
        row.append(data.get("sign") if moving == axis == "J2" else None)
    return row


def _csv(stream, trace):
    writer = csv.writer(stream)
    metadata = ("timestamp", "host_s", "received_host_s", "sim_s", "board_ms", "age_s", "device_id",
                "is_mock", "connection_id", "motion_id", "action", "state", "measurement_source",
                "board_id", "board_segment", "model_sha256", "aligned", "sample_time_s")
    columns = [(source, metric) for source in SOURCES for metric in ("angle", "velocity", "acceleration")]
    suffix = dict(angle="", velocity="_s", acceleration="_s2")
    elbow = any(f["device_id"] == d2f_model.ELBOW_ID for f in trace.frames)
    sensors = elbow or any(f["device_id"] == d2f_model.ID for f in trace.frames)
    board = any(f.get("clock") == BOARD_CLOCK for f in trace.frames)
    writer.writerow(["sample", "elapsed_s", *metadata, "phase", "joint", "position_unit",
                     *(f"{s}_{unit}{suffix[m]}" for unit in ("deg", "mm") for s, m in columns),
                     "pulses", "measured_minus_commanded_deg", "measured_minus_commanded_mm",
                     *(_SENSOR_COLUMNS if sensors else ()), *(_ELBOW_COLUMNS if elbow else ()),
                     *((*_BOARD_FIELDS, "approx_measured_minus_commanded_deg") if board else ())])
    for axis in trace.joints or [""]:
        curves = [trace.values(s, axis, m, unit) for unit in ("deg", "mm") for s, m in columns]
        for i, frame in enumerate(trace.frames):
            values = [i, trace.times[i], *(frame.get(key) for key in metadata), frame["telemetry"].get("phase"),
                      axis, units(frame).get(axis), *(curve[i] for curve in curves), frame["pulses"].get(axis),
                      frame["error_deg"].get(axis), frame["error_mm"].get(axis)]
            if sensors:
                values.extend(_sensor_cells(frame, axis, elbow))
            if board:
                values.extend(_board_cells(frame, axis))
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
