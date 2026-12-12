"""按主机观察时刻读取已录的角度。各时钟和无效轴均保留录制时的含义。"""
from bisect import bisect_left
import csv
from dataclasses import dataclass, field
import json
from math import hypot, isclose, isfinite, sqrt
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from .board_feedback import AXES, unique_fields


STATUS = {"fresh":"帧有效", "partial":"部分轴无效", "invalid":"两轴无效", "waiting":"等待 RX",
          "stale":"断流", "disconnected":"已断开"}
MAX_ROWS = 250_000
MAX_LINE = 4 * 1024 * 1024


@dataclass(slots=True, frozen=True)
class Axis:
    sim: float | None
    observed: float | None
    delta: float | None
    reason: str


@dataclass(slots=True, frozen=True)
class Row:
    host: float
    utc: str
    board: int | None
    age: float | None
    sim: float
    status: str
    axes: tuple


@dataclass
class Section:
    source: str
    port: str
    model: str
    board_segment: int
    begins: str
    ends: str = "文件结束，未见 closed"
    rows: list = field(default_factory=list)
    times: list = field(default_factory=list)
    display: list = field(default_factory=list)
    stats: list = field(default_factory=list)

    def nearest(self, host):
        i = min(bisect_left(self.times, host), len(self.times)-1)
        return i-1 if i and host-self.times[i-1] <= self.times[i]-host else i

    def prepare(self, cancelled):
        # Only the plot is reduced. Each bin retains real extrema of all six series.
        window = max(1, (len(self.rows)+95)//96)
        rms = [0., 0.]
        counts = [0, 0]
        peaks = [None, None]
        selected = {0, len(self.rows)-1}
        for first in range(0, len(self.rows), window):
            extremes = {}
            for i in range(first, min(first+window, len(self.rows))):
                if i % 256 == 0 and cancelled():
                    raise InterruptedError("已取消读取")
                row = self.rows[i]
                for n, axis in enumerate(row.axes):
                    if axis.delta is not None:
                        counts[n] += 1
                        count = counts[n]
                        rms[n] = hypot(rms[n] * sqrt((count-1)/count), axis.delta / sqrt(count))
                        if peaks[n] is None or abs(axis.delta) > abs(self.rows[peaks[n]].axes[n].delta):
                            peaks[n] = i
                    if window == 1:
                        selected.add(i)
                        continue
                    for k, value in enumerate((axis.sim, axis.observed, axis.delta)):
                        if value is None:
                            continue
                        extrema = extremes.setdefault((n,k), [value,i,value,i])
                        if value < extrema[0]:
                            extrema[:2] = value,i
                        if value > extrema[2]:
                            extrema[2:] = value,i
            for _, lo, _, hi in extremes.values():
                selected.update((lo, hi))
        self.display = sorted(selected)
        self.stats = [(count, value if count else None, peak) for count,value,peak in zip(counts,rms,peaks)]


def number(value, name):
    if type(value) not in (int,float) or not isfinite(value):
        raise ValueError(f"{name} 须为有限数")
    return float(value)


def short_text(value, name):
    if not isinstance(value,str) or len(value)>1024:
        raise ValueError(f"{name} 须为不超过 1024 字的文本")
    return value


def read_row(data):
    host = number(data["elapsed_s"], "主机观察时刻 elapsed_s")
    sim = number(data["sim_s"], "sim_s")
    board, age = data["board_ms"], data["age_s"]
    if board is not None and (type(board) is not int or not 0 <= board < 2**32):
        raise ValueError("board_ms 超出板时钟范围")
    age = None if age is None else number(age,"age_s")
    if min(host, sim, age or 0.) < 0:
        raise ValueError("主机、仿真时钟和帧龄须为非负数")
    segment = data["segment"]
    if type(segment) is not int or segment < 1:
        raise ValueError("板段 segment 须为正整数")
    status = data["status"]
    if not isinstance(status,str) or status not in STATUS:
        raise ValueError("未识别的观察状态 status")
    utc = short_text(data.get("timestamp",""), "timestamp")
    groups = [data[k] for k in ("sim_deg", "observed_deg", "delta_deg", "reasons")]
    if not all(isinstance(g,dict) for g in groups):
        raise ValueError("角度与原因须为具名轴字典")
    axes = []
    for axis in AXES:
        s, o, d = [number(g[axis], axis) if g.get(axis) is not None else None for g in groups[:3]]
        reason = short_text(groups[3].get(axis,""), f"{axis} 缺测说明")
        if o is not None and (status not in ("fresh","partial") or board is None or reason):
            raise ValueError(f"{axis} 观测角与状态、板时刻或缺测说明冲突")
        if d is not None and (s is None or o is None or not isclose(o-s,d,rel_tol=1e-9,abs_tol=1e-7)):
            raise ValueError(f"{axis} 原录角差与同条观测、模拟角不符")
        if d is None and not reason:
            reason = STATUS[status] if status not in ("fresh","partial") else "缺少同条有效角差"
        axes.append(Axis(s, o, d, reason))
    return segment, Row(host, utc, board, age, sim, status, tuple(axes))


def read(path, cancelled=lambda:False, progress=lambda *_:None):
    sections, active, previous = [], None, None
    source, port, model = "unknown", "", ""
    connection = False
    count = 0
    with Path(path).open("rb") as stream:
        original = os.fstat(stream.fileno())
        n = 0
        while True:
            if cancelled():
                raise InterruptedError("已取消读取")
            line = stream.readline(MAX_LINE+1)
            if not line:
                break
            n += 1
            try:
                if len(line) > MAX_LINE:
                    raise ValueError("单行超过 4 MiB")
                event = json.loads(line, object_pairs_hook=unique_fields)
                tag = event["event"]
                if n % 128 == 1:
                    progress("读取主机观察",stream.tell(),original.st_size)
                if tag == "open":
                    if active is not None:
                        active.ends = "下一次连接开始"
                    source,port,model = (short_text(event.get(k,""),k) for k in ("source","port","model_sha256"))
                    connection,active,previous = True,None,None
                elif tag == "error" and active is not None:
                    active.ends = "录制错误 · " + short_text(event.get("message",""), "message")
                elif tag == "closed":
                    if active is not None and not active.ends.startswith("录制错误"):
                        active.ends = "连接记录结束"
                    connection,active,previous = False,None,None
                elif tag == "encoder_observation":
                    if not connection:
                        raise ValueError("观察记录缺少对应的 open 连接")
                    segment, row = read_row(event)
                    if previous and row.host < previous.host:
                        raise ValueError("同一连接内的主机观察时刻倒退")
                    boundary = ""
                    if active is None:
                        boundary = "连接开始"
                    elif active.board_segment != segment:
                        boundary = "板段改变"
                    elif previous.board is not None and row.board is not None and row.board < previous.board:
                        boundary = "板时钟回跳"
                    elif row.sim < previous.sim:
                        boundary = "仿真时钟回跳"
                    if boundary:
                        if active is not None:
                            active.ends = boundary
                        active = Section(source, port, model, segment, boundary)
                        sections.append(active)
                    count += 1
                    if count > MAX_ROWS:
                        raise ValueError(f"观察事件超过 {MAX_ROWS} 条，建议按一次试验录制")
                    active.rows.append(row)
                    active.times.append(row.host)
                    previous = row
            except (ValueError, KeyError, TypeError, OverflowError, RecursionError) as exc:
                raise ValueError(f"第 {n} 行记录无效 · {exc}") from exc
        final = os.fstat(stream.fileno())
        if (final.st_size,final.st_mtime_ns) != (original.st_size,original.st_mtime_ns):
            raise ValueError("文件正在变化，请在结束录制后重新打开")
    if not sections:
        raise ValueError("文件没有 encoder_observation 当时观察。只有原始 RX 的记录可用「历史 RX」与当前仿真对照。")
    for i,section in enumerate(sections):
        if cancelled():
            raise InterruptedError("已取消读取")
        progress("整理按轴统计和显示点", i,len(sections))
        section.prepare(cancelled)
    return sections


def export_csv(path, sections, cancelled=lambda:False, progress=lambda *_:None):
    dest = Path(path)
    if dest.suffix.lower() != ".csv":
        raise ValueError("请选择新的 .csv 文件")
    if dest.exists():
        raise FileExistsError("目标文件已经存在，请使用新的文件名")
    total = sum(len(s.rows) for s in sections)
    columns = ["section","boundary","end_reason","source","port","model_sha256","board_segment","observation",
               "host_elapsed_s","host_timestamp","board_ms","age_s","sim_s","status","joint",
               "sim_deg","observed_deg","delta_deg","reason"]
    tmp = NamedTemporaryFile(dir=dest.parent, suffix=".tmp", delete=False, mode="w", encoding="utf-8-sig", newline="")
    stage = Path(tmp.name)
    try:
        with tmp:
            writer = csv.writer(tmp)
            writer.writerow(columns)
            count = 0
            for i,section in enumerate(sections,1):
                for j,row in enumerate(section.rows,1):
                    if count % 128 == 0:
                        if cancelled():
                            raise InterruptedError("已取消导出")
                        progress("导出原观察事件",count,total)
                    for name,axis in zip(AXES,row.axes):
                        values=(i,section.begins,section.ends,section.source,section.port,section.model,section.board_segment,
                            j,row.host,row.utc,row.board,row.age,row.sim,row.status,name,axis.sim,axis.observed,axis.delta,axis.reason)
                        writer.writerow("'"+v if isinstance(v,str) and (v.lstrip().startswith(("=","+","-","@")) or
                                        v.startswith(("\t","\r","\n"))) else v for v in values)
                    count += 1
        if cancelled():
            raise InterruptedError("已取消导出")
        if os.name == "nt":
            stage.rename(dest)
        else:
            os.link(stage,dest)
        return count
    finally:
        stage.unlink(missing_ok=True)
