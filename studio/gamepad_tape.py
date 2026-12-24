"""ArmStudio local input takes. CLI playback needs only this file and gamepad_exchange.py."""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
from queue import Empty, Queue
import sys
from tempfile import NamedTemporaryFile
from threading import Thread
from time import monotonic_ns, sleep

if __package__:
    from .gamepad_exchange import AXES, MAX_AGE_NS, Publisher, SCHEMA as SNAPSHOT, read_snapshot_bytes, replace_snapshot, snapshot_time_ns
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from gamepad_exchange import AXES, MAX_AGE_NS, Publisher, SCHEMA as SNAPSHOT, read_snapshot_bytes, replace_snapshot, snapshot_time_ns

SCHEMA = "armstudio.gamepad-take/v1"
MARKER = "armstudio.gamepad-playback/v1"
MAX_FRAMES = 100_000
MAX_BYTES = 24 * 1024 * 1024
KINDS = ("keyboard", "screen", "xinput", "snapshot")
NEUTRAL = {a: 0. for a in AXES}


def _json_file(path, limit, *, live=False):
    data = read_snapshot_bytes(path, limit, live=live)
    return _parse_json(data, limit)


def _parse_json(data, limit):
    if len(data) > limit:
        raise ValueError("文件超过读取上限")
    try:
        return json.loads(data.decode("utf-8-sig"))
    except RecursionError as exc:
        raise ValueError("JSON 嵌套过深") from exc


@contextmanager
def _atomic_output(path, mode, **options):
    stream = NamedTemporaryFile(mode, dir=path.parent, delete=False, **options)
    tmp = Path(stream.name)
    try:
        with stream:
            yield stream
        replace_snapshot(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _atomic_json(path, doc):
    with _atomic_output(path,"w",encoding="utf8") as stream:
        json.dump(doc, stream, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        stream.write("\n")


def read_take(path):
    doc = _json_file(path, MAX_BYTES)
    if (not isinstance(doc, dict) or doc.get("schema") != SCHEMA or doc.get("axes") != list(AXES)
            or doc.get("stage") != "calibrated_before_deadzone"):
        raise ValueError("输入录像版本、轴顺序或采样阶段不匹配")
    source = doc.get("source")
    if not isinstance(source, dict) or source.get("kind") not in KINDS or not isinstance(source.get("label"), str):
        raise ValueError("缺少录制源说明")
    frames = doc.get("frames")
    if not isinstance(frames, list) or not 2 <= len(frames) <= MAX_FRAMES:
        raise ValueError("录像需要 2 至 100000 个采样")
    previous = None
    for frame in frames:
        if not isinstance(frame, list) or len(frame) != 3:
            raise ValueError("采样格式无效")
        stamp, values, enable = frame
        if (type(stamp) is not int or (stamp != 0 if previous is None else not 0 < stamp-previous <= MAX_AGE_NS)
                or type(enable) is not bool or not isinstance(values, list) or len(values) != len(AXES)
                or any(type(v) not in (float, int) or not -1 <= v <= 1 for v in values)):
            raise ValueError("采样时序、轴值或使能位无效，最长允许连续间隔 250 ms")
        previous = stamp
    return doc


class TakeRecorder:
    def __init__(self, kind, label, identity):
        self.identity = identity
        self.source = {"kind": kind, "label": label}
        if kind == "snapshot":
            self.source["session"] = identity.rsplit("/",1)[-1]
        self.frames = []
        self.origin = None

    def add(self, identity, stamp, axes, enable):
        if identity != self.identity:
            raise ValueError("输入来源变化")
        if self.origin is None:
            self.origin = stamp
        t = stamp - self.origin
        if self.frames:
            delta = t - self.frames[-1][0]
            if delta == 0:
                return
            if not 0 < delta <= MAX_AGE_NS:
                raise ValueError("输入采样中断或时间倒退")
        if len(self.frames) >= MAX_FRAMES:
            raise ValueError("已到录像采样上限")
        self.frames.append([t, [float(axes[a]) for a in AXES], bool(enable)])

    def save(self, path, reason):
        if len(self.frames) < 2:
            raise ValueError("有效输入不足两帧")
        extra = {}
        if __package__:
            from .record_metadata import metadata
            extra["metadata"] = metadata("gamepad", device={"kind":self.source["kind"]},
                                         clock="relative_ns", units={"time":"ns","axis":"normalized"})
        _atomic_json(path, dict(**extra, schema=SCHEMA, axes=list(AXES), stage="calibrated_before_deadzone",
                                source=self.source, ended=reason, frames=self.frames))


def marker_for(output):
    return Path(str(output) + ".armstudio-playback.json")


def replay_origin(output, session):
    try:
        marker = _json_file(marker_for(output), 4096)
    except (OSError, ValueError):
        return False
    return isinstance(marker,dict) and marker.get("schema") == MARKER and marker.get("session") == session


def _controls(commands):
    pending = b""
    while True:
        part = os.read(sys.stdin.fileno(), 256)
        if not part:
            commands.put("stop")
            return
        pending += part
        while b"\n" in pending:
            line, pending = pending.split(b"\n", 1)
            commands.put(line.strip().decode("ascii", errors="ignore"))
        if len(pending) > 256:
            pending = b""


def _output_owner(path):
    row = _json_file(path,4096,live=True)
    if not isinstance(row,dict) or row.get("schema") != SNAPSHOT or type(row.get("mono_ns")) is not int:
        raise ValueError("输出位置已有其他类型的文件")
    return row.get("session"), row["mono_ns"]


def play(take_path, output, *, stdio=False, lead_s=2.0):
    take_path, output = Path(take_path).resolve(), Path(output).resolve()
    doc = read_take(take_path)
    if take_path == output or take_path == marker_for(output) or not 0.12 <= lead_s <= 120.:
        raise ValueError("请选择独立快照路径，并在 0.12 至 120 秒之间设置中立准备时间")
    marker = marker_for(output)
    writer = Publisher(output)
    previous_marker = None
    marked = False

    def claim_output():
        nonlocal previous_marker, marked
        if output.exists():
            _, prior_stamp = _output_owner(output)
            if snapshot_time_ns()-prior_stamp <= MAX_AGE_NS:
                raise ValueError("该快照有活动发布源，请为回放选择独立路径")
        if not marked:
            if marker.exists():
                previous_marker = read_snapshot_bytes(marker,4096)
                old = _parse_json(previous_marker,4096)
                if not isinstance(old,dict) or old.get("schema") != MARKER:
                    raise ValueError("回放标识文件位置已被占用")
            _atomic_json(marker, dict(schema=MARKER, session=writer.session, take=take_path.name))
            marked = True

    def undo_claim():
        if marked:
            if previous_marker is None:
                marker.unlink(missing_ok=True)
            else:
                with _atomic_output(marker,"wb") as stream:
                    stream.write(previous_marker)

    def still_owner():
        if _output_owner(output)[0] != writer.session:
            raise ValueError("回放输出已由其他发布源接管")

    writer.publish(NEUTRAL,False,before_replace=claim_output,on_failure=undo_claim)
    print(json.dumps(dict(event="started", session=writer.session, output=str(output)), ensure_ascii=True), flush=True)
    commands = Queue()
    if stdio:
        Thread(target=_controls, args=(commands,),daemon=True).start()
    frames = doc["frames"]
    elapsed = -int(1e9*lead_s)
    last = monotonic_ns()
    next_beat = last
    index = -1
    paused = False
    try:
        while True:
            now = monotonic_ns()
            if now-last > MAX_AGE_NS:
                raise ValueError("回放心跳中断，请重新开始")
            if not paused:
                elapsed += now-last
            last = now
            try:
                command = commands.get_nowait()
            except Empty:
                command = ""
            if command == "stop":
                break
            if command in ("pause","resume"):
                paused = command == "pause"
                next_beat = now
                print(json.dumps({"event":"paused" if paused else "resumed"}),flush=True)
            if not paused and elapsed > frames[-1][0]+220_000_000:
                break
            changed = False
            while not paused and index+1 < len(frames) and elapsed >= frames[index+1][0]:
                index += 1
                changed = True
            if changed or now >= next_beat:
                if paused or index < 0 or (elapsed > frames[-1][0] and not changed):
                    writer.publish(NEUTRAL,False,before_replace=still_owner)
                else:
                    writer.publish(dict(zip(AXES,frames[index][1])),frames[index][2],before_replace=still_owner)
                next_beat = now+30_000_000
            until_frame = frames[index+1][0]-elapsed if not paused and index+1<len(frames) else 20_000_000
            sleep(min(.008,max(.0001,min(until_frame,next_beat-now)/1e9)))
    except BaseException:
        try:
            writer.publish(NEUTRAL,False,before_replace=still_owner)
        except (OSError, ValueError):
            pass
        raise
    writer.publish(NEUTRAL,False,before_replace=still_owner)
    print(json.dumps({"event":"stopped"}),flush=True)


def main():
    parser = argparse.ArgumentParser(description="按录制的时间间隔发布沙盒手柄输入")
    parser.add_argument("take",type=Path)
    parser.add_argument("output",type=Path)
    parser.add_argument("--lead",type=float,default=2.,help="开始前发布中立状态的秒数")
    parser.add_argument("--stdio",action="store_true",help="通过标准输入接收 pause、resume、stop，每行一条")
    args = parser.parse_args()
    try:
        play(args.take,args.output,stdio=args.stdio,lead_s=args.lead)
    except KeyboardInterrupt:
        pass
    except (ValueError,OSError) as exc:
        print(json.dumps({"error":str(exc)}, ensure_ascii=True),file=sys.stderr,flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
