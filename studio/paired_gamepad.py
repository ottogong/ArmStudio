"""读取两个沙盒逐帧核对后导出的 paired.csv；只有共同观测的帧进入时间轴。"""
import csv
from dataclasses import dataclass
from math import isfinite


SIDES = ("2d", "3d")
JOINTS = ("J1", "J2")
METRICS = ("target", "feedback")
COLUMNS = ("session", "frame", "source_ns", "LX", "LY", "enable",
           *(f"{side}_{name}" for side in SIDES for name in ("phase", "observed_age_ms", "sim_s")),
           *(f"{side}_{joint}_{metric}_deg" for side in SIDES for joint in JOINTS for metric in METRICS))


def number(text):
    value = float(text)
    if not isfinite(value):
        raise ValueError("数值必须有限")
    return value


@dataclass
class PairSeries:
    signal: str
    unit: str
    points: list


def read_pairs(path, cancelled):
    sessions = {}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream,strict=True)
        columns = reader.fieldnames or ()
        missing = set(COLUMNS) - set(columns)
        if missing or len(set(columns)) != len(columns):
            raise ValueError("需要同源联调生成的 paired.csv，表头重复或缺少列 " + "、".join(sorted(missing)))
        for raw in reader:
            if cancelled.is_set():
                raise InterruptedError()
            try:
                if None in raw or None in raw.values():
                    raise ValueError("此行字段数与表头不同")
                session = raw["session"].strip()
                frame, stamp = int(raw["frame"]), int(raw["source_ns"])
                if not session or frame < 0 or stamp < 0 or raw["enable"] not in ("True","False"):
                    raise ValueError("源会话、帧号、时标或使能字段无效")
                row = {key:number(raw[key]) for key in COLUMNS if key not in (
                    "frame","session","source_ns","enable","2d_phase","3d_phase")}
                if max(abs(row["LX"]),abs(row["LY"])) > 1:
                    raise ValueError("摇杆值超出 [-1, 1]")
                row.update(frame=frame, source_ns=stamp, enable=raw["enable"]=="True")
                for side in SIDES:
                    row[f"{side}_phase"] = raw[f"{side}_phase"].strip()
                    if not row[f"{side}_phase"] or min(row[f"{side}_sim_s"],row[f"{side}_observed_age_ms"]) < 0:
                        raise ValueError("接收状态为空或接收时间无效")
                group = sessions.setdefault(session, [])
                if group and (frame <= group[-1]["frame"] or stamp <= group[-1]["source_ns"]):
                    raise ValueError("同一会话的帧号和源时标必须严格递增")
                row["t"] = (stamp - (group[0]["source_ns"] if group else stamp))/1e9
                row["break_before"] = bool(group and frame != group[-1]["frame"]+1)
                group.append(row)
            except (ValueError, TypeError, AttributeError, KeyError) as exc:
                raise ValueError(f"第 {reader.line_num} 行 · {exc}") from exc
    if not sessions:
        raise ValueError("没有两端共同收到的源帧")
    return dict(sorted(sessions.items(), key=lambda item:item[1][0]["source_ns"]))


def joint_series(rows, joint):
    points = []
    for row in rows:
        point = dict(t=row["t"], break_before=row["break_before"])
        for series, side in zip(("a","b"), SIDES):
            point[series] = {metric:row[f"{side}_{joint}_{metric}_deg"] for metric in METRICS}
        points.append(point)
    return PairSeries(joint, "°", points)
