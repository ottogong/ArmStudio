"""Read-only import checks. Optionally pass the independent panel's feedback.jsonl."""
import csv
import json
import sys
from datetime import datetime, timedelta
from math import isclose, radians
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio.control import Session
from studio.hardware.feedback import Observer, Projection, Trace, expand_d2f7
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


def check_elbow(tmp, read, shoulder):
    # The J6 magnet can turn either way. The board reports positive travel
    # once the sign is established. J5 remains a raw shoulder reading.
    deg = 360/16384
    samples = []
    for angle, steps in ((5, 160), (15, 467), (45, 1400)):
        target = 360*steps/11200
        data = dict(shoulder["telemetry"], firmware="D2F4", mode=f"E{angle}", sign=-1,
                    j1=2500*deg, j2=7199*deg, drift=-2*deg, delta=deg,
                    peak=(round(target/deg)-1)*deg, final=deg, unheld=-3*deg, released=None)
        samples.append(dict(event="sample", host_s=angle, state="holding", connection_id="elbow",
                            motion_id=f"motion-{angle}", is_mock=False, device_id="xh09_elbow_feedback",
                            action="test_j2_feedback", params=dict(angle=angle, confirmed=True), telemetry=data))
    held = dict(samples[-1], host_s=46, action="hold", params=dict(confirmed=True),
                telemetry=dict(data, mode="LOCK", reason="HELD", phase="HELD", sign=0,
                               peak=None, final=None, unheld=2*deg))
    released = dict(samples[-1], host_s=47, state="connected", action="", params={},
                    telemetry=dict(data, group=0, holding=False, enabled=0, remaining_ms=0, released=2*deg))
    stale = dict(samples[-1], host_s=48, state="fault")
    trace = read([*samples, held, released, stale])
    assert trace.frames[0]["measured_axes"] == ["J2"]
    assert trace.frames[0]["measured_deg"] == {"J2": 90-deg}
    assert not trace.frames[-1]["sensor_deg"]
    outward = dict(samples[0]["telemetry"], phase="OUT", reason="RUN", delta=-8*deg, sign=0,
                   ready=0, steps=5, peak=None, final=None, unheld=None)
    early = read([dict(samples[0], state="running", telemetry=outward)])
    assert early.frames[0]["measured_deg"] == {"J2": 90-8*deg}
    assert early.frames[0]["pulses"] == {"J1": 0, "J2": 5}
    wrong = read([dict(samples[0], device_id="xh09_feedback"),
                  dict(samples[0], telemetry=dict(samples[0]["telemetry"], firmware="D2F3"))])
    assert not any(f["measured_deg"] or f["commanded_deg"] for f in wrong.frames)
    with Session.load(ROOT/"examples/V2_J1_J2") as session:
        projection = Projection(session.engine)
        pose = projection.pose(dict(trace.frames[0], simulation_si={"J1": .5}), "measured")
        assert pose["J1"] == 0 and isclose(pose["J2"], radians(90-deg))
        assert not projection.pose(trace.frames[-1], "measured")
        assert projection.pose(shoulder, "measured")["J2"] == radians(90)
        service = SimpleNamespace(status=lambda: dict(samples[0], host_s=perf_counter()),
                                  capabilities=lambda: {"joints": ["J1", "J2"]})
        with patch.object(session, "board_encoders", return_value={"connection_id": "other"}):
            live = Observer(service, session).snapshot()
        assert live["measured_deg"] == {"J2": 90-deg} and not live["board_id"]
    report = tmp / "elbow.csv"
    save_trace(report, trace)
    with report.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 12
    for i, sample in enumerate(samples):
        j1, j2 = rows[i], rows[6+i]
        source = sample["telemetry"]
        assert j1["sensor_port"] == "J5" and float(j1["sensor_raw_deg"]) == source["j1"]
        assert j2["sensor_port"] == "J6" and float(j2["sensor_raw_deg"]) == source["j2"]
        assert float(j2["measured_deg"]) == 90-deg and not j1["measured_deg"]
        assert float(j1["j1_raw_drift_deg"]) == -2*deg and not j2["j2_raw_drift_deg"]
        assert float(j2["j2_peak_deg"]) == source["peak"] and not j1["j1_peak_deg"]
        assert float(j2["j2_held_return_deg"]) == deg and not j1["j1_held_return_deg"]
        assert float(j2["j2_pull_in_deg"]) == -3*deg and not j1["j1_pull_in_deg"]
        assert j2["j2_sensor_sign"] == "-1" and not j1["j2_sensor_sign"]
    assert isclose(float(rows[8]["j2_out_deviation_deg"]), -deg)
    assert float(rows[3]["j1_pull_in_deg"]) == 2*deg and not rows[9]["j2_pull_in_deg"]
    assert not rows[3]["j1_raw_drift_deg"] and not rows[9]["j2_raw_drift_deg"]
    assert float(rows[10]["j2_released_return_deg"]) == 2*deg and not rows[4]["j1_released_return_deg"]
    assert not rows[5]["sensor_raw_deg"] and not rows[11]["j2_peak_deg"]
    mixed = tmp / "mixed.csv"
    opposite = dict(samples[0], telemetry=dict(samples[0]["telemetry"], sign=1, j2=7201*deg))
    save_trace(mixed, read([shoulder, opposite]))
    with mixed.open(encoding="utf-8-sig", newline="") as stream:
        old1, new1, old2, new2 = csv.DictReader(stream)
    assert float(old1["j1_peak_deg"]) == 90 and not new1["j1_peak_deg"]
    assert not old2["j2_peak_deg"] and new2["j2_peak_deg"]
    assert not old2["j2_sensor_sign"] and new2["j2_sensor_sign"] == "1"


def check_board_time(tmp, read):
    deg = 360 / 16384

    def point(i, ticket="c0000001", raw5=100, raw6=8000, phase="OUT", steps=20):
        return dict(seq=i, board_us=(2**32-25_000+i*10_000) % 2**32, ticket=ticket,
                    mode="E45", phase=phase, steps=steps, raw5=raw5, raw6=raw6,
                    delta=i*deg, drift=deg, j1=None if raw5 < 0 else raw5*deg,
                    j2=None if raw6 < 0 else raw6*deg)

    def batch(i, items, **changes):
        status = dict(firmware="D2F7", samples=items, pins_ok=1, mode="E45", phase="OUT",
                      ticket="c0000001", sample_gap=False, peak=None, seq=i)
        status.update(changes)
        return dict(event="sample", device_id="xh09_elbow_feedback", is_mock=False,
                    action="test_j2_feedback", params=dict(confirmed=True, angle=45),
                    motion_id=status["ticket"], host_s=i*0.15, connection_id="one",
                    state="running", telemetry=status, seq=i)

    ticket = "c0000002"
    first = batch(3, [point(1), point(2, raw5=-1), point(3, raw6=-2)])
    second = batch(6, [point(2), point(3), point(4), point(5), point(6, phase="BACK")],
                   peak=45., phase="DONE", final=-deg)
    another = batch(8, [point(7, phase="DONE", steps=0), point(8, ticket)],
                    ticket=ticket, peak=44., final=0.)
    missing = batch(9, [], ticket=ticket, sample_gap=True)
    last = batch(11, [point(9, ticket), point(11, ticket, raw5=-3, raw6=-4, phase="DONE", steps=0)],
                 ticket=ticket, phase="DONE", final=.01, peak=44.)
    fault = dict(last, event="fault", state="fault", telemetry={})
    rows = [first, second, another, missing, last, fault]
    trace = read(rows)
    frames = trace.frames
    assert len(frames) == 11 and not frames[-1]["measured_deg"]
    assert [f["telemetry"]["seq"] for f in frames[:-1]] == [*range(1, 10), 11]
    assert all("samples" not in f["telemetry"] for f in frames)
    assert all(not f["aligned"] and not f["error_deg"] for f in frames)
    assert frames == Trace(expand_d2f7(expand_d2f7(rows))).frames
    assert frames[2]["telemetry"]["board_us"] == 5000
    assert frames[2]["board_ms"] > frames[1]["board_ms"]
    assert frames[2]["host_s"] == frames[1]["host_s"] == first["host_s"]
    assert isclose(trace.times[9], .1)
    assert trace.breaks == {7, 8, 9, 10}
    assert frames[1]["sensor_deg"] == {"J2": 8000*deg}
    assert frames[2]["sensor_deg"] == {"J1": 100*deg} and not frames[2]["measured_deg"]
    assert frames[2]["commanded_deg"] and not frames[9]["sensor_deg"]
    assert trace.values("measured", "J2", "sensor")[2] is None
    speed = trace.values("measured", "J2", "velocity")
    assert isclose(speed[1], -100*deg) and speed[2] is speed[3] is None
    assert frames[4]["telemetry"]["peak"] is None and frames[5]["telemetry"]["peak"] == 45.
    assert frames[6]["motion_id"] == "c0000001" and frames[6]["telemetry"]["peak"] == 45.
    assert frames[6]["telemetry"]["final"] == -deg
    assert frames[7]["motion_id"] == ticket and frames[7]["telemetry"]["peak"] is None
    unknown = read([another]).frames[0]
    assert not unknown["action"] and not unknown["measured_deg"] and unknown["sensor_deg"]
    live = read([dict(first, sim_s=0., received_host_s=first["host_s"])])
    assert len(live.frames) == 1 and "samples" not in live.frames[0]["telemetry"]
    saved = tmp / "board.jsonl"
    save_trace(saved, trace)
    assert load_trace(saved).frames == frames
    altered = dict(frames[0], telemetry=dict(frames[0]["telemetry"], raw6=-1))
    checked = read([altered]).frames[0]
    assert checked["sensor_deg"] == {"J1": 100*deg} and not checked["measured_deg"]
    csv_path = tmp / "board.csv"
    save_trace(csv_path, trace)
    with csv_path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))[len(frames):]
    assert rows[2]["seq"] == "3" and rows[2]["board_us"] == "5000"
    assert rows[2]["steps"] == "20" and rows[2]["raw6"] == rows[2]["j2_error"] == "-2"
    assert not rows[2]["approx_measured_minus_commanded_deg"]
    assert rows[1]["raw5"] == rows[1]["j1_error"] == "-1"
    assert not rows[1]["measured_minus_commanded_deg"]
    assert isclose(float(rows[1]["approx_measured_minus_commanded_deg"]), 20*360/11200-2*deg)
    assert rows[9]["j1_error"] == "-3" and rows[9]["j2_error"] == "-4"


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
    assert "j2_peak_deg" not in j1
    check_elbow(tmp, read, trace.frames[-1])
    check_board_time(tmp, read)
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
