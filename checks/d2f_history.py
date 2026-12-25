"""Read-only import checks. Optionally pass the independent panel's feedback.jsonl."""
import csv
import json
import sys
from datetime import datetime, timedelta
from math import isclose
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio.hardware.feedback_io import load_trace, save_trace


def run(firmware, mode, count, hour):
    start = datetime(2026, 1, 1, hour)
    grouped = firmware != "D2F1"
    deg = 360/16384
    travel = round(count*16384/11200)*deg
    log = dict(port="offline", firmware=firmware, mode=mode)
    yield dict(log, at=start.isoformat(), event="start", status={})
    for i, phase in enumerate(("SETTLE", "OUT", "WAIT_OUT", "BACK", "WAIT_BACK", "DONE")):
        steps = [0, count//2, count, count//2, 0, 0][i]
        delta = round(steps*16384/11200)*deg
        done = phase == "DONE"
        status = dict(phase=phase, reason="DONE" if done else "RUN", mode=mode, ticket="ac000001",
                      enabled=int(grouped or not done), ready=int(done), sign=int(i >= 3),
                      seq=100+i*5, errors=0, j1=(16000*deg+delta) % 360, j2=7000*deg,
                      delta=delta, drift=0., target=travel if i < 3 else 0., steps=steps,
                      trim_out=0, trim_back=0, peak=travel if i >= 3 else None,
                      final=0. if done else None, age_ms=4, pins_ok=1,
                      released=0. if done and not grouped else None, unheld=0. if i >= 3 else None)
        if grouped:
            status.update(group=1, remaining_ms=100000-50*i)
        if firmware == "D2F3":
            status.update(retries=1)
        sample = dict(log, at=(start+timedelta(milliseconds=50*i)).isoformat(), status=status)
        yield dict(sample, event="reply")
    yield dict(sample, event="done")


def check(tmp):
    path = tmp / "feedback.jsonl"

    def read(rows):
        path.write_text("".join(json.dumps(r)+"\n" for r in rows), encoding="utf8")
        return load_trace(path)

    first = list(run("D2F1", "PROBE", 64, 4))
    runs = [*first, *run("D2F2", "S15", 467, 5), *run("D2F3", "S90", 2800, 6)]
    runs.insert(2, first[1])
    runs.append(dict(runs[-1], event="abort", status={"phase": "FAULT"}))
    trace = read(runs)
    assert len(trace.frames) == 18 and trace.times[-1] == .75
    assert {6, 12} <= trace.breaks
    assert trace.values("commanded", "J1", "velocity")[6] is None
    assert trace.frames[5]["telemetry"]["enabled"] == 0
    assert trace.frames[-1]["telemetry"]["enabled"] == 3
    assert trace.frames[-1]["telemetry"]["retries"] == 1
    assert trace.frames[-1]["measured_deg"]["J1"] == 0
    assert isclose(trace.frames[-3]["commanded_deg"]["J1"], 45)
    assert trace.frames[-3]["measured_deg"]["J1"] == 45
    assert all(f.get("board_ms") is None for f in trace.frames)
    assert all(not f["error_deg"] for f in trace.frames)
    saved = tmp / "export.jsonl"
    save_trace(saved, trace)
    assert load_trace(saved).frames == trace.frames
    stale = dict(trace.frames[-1], state="fault")
    report = tmp / "export.csv"
    save_trace(report, read([trace.frames[-1], stale]))
    with report.open(encoding="utf-8-sig", newline="") as stream:
        j1, stale1, j2, stale2 = csv.DictReader(stream)
    assert (j1["sensor_port"], j2["sensor_port"]) == ("J5", "J6")
    assert float(j1["j1_peak_deg"]) == 90 and not j2["j1_peak_deg"]
    assert float(j2["j2_raw_drift_deg"]) == 0 and not j1["j2_raw_drift_deg"]
    assert float(j2["sensor_raw_deg"]) == trace.frames[-1]["sensor_deg"]["J2"]
    assert not stale1["sensor_raw_deg"] and not stale2["j2_raw_drift_deg"]
    for change in (dict(age_ms=35), dict(j1=360), dict(steps=65), dict(seq=100),
                   dict(ticket="ac000003"), dict(phase="FAULT"), dict(trim_out=1)):
        bad = dict(first[2], status=dict(first[2]["status"], **change))
        try:
            read(first[:2]+[bad])
        except ValueError as exc:
            assert "3" in str(exc)
        else:
            raise AssertionError(change)


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        check(Path(directory))
    for name in sys.argv[1:]:
        capture = load_trace(name)
        ends = [f["telemetry"] for f in capture.frames if f["telemetry"]["phase"] == "DONE"
                and f["telemetry"]["ready"]]
        print(len(capture.frames), "samples", len(ends), "completed")
        for end in ends:
            print(end["firmware"], end["mode"], end["peak"], end["final"])
    print("D2F history OK")
