"""软件生成 MT6701 RX，测量导入与换源开销，核对原样本和缺测区间。"""
import argparse
from base64 import b64encode
import ctypes as ct
from ctypes import wintypes as wt
from datetime import datetime, timedelta, timezone
from hashlib import file_digest
import json
from math import degrees
from pathlib import Path
import os
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
import traceback
from unittest.mock import patch


HERE = Path(__file__).resolve()
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT), str(HERE.parent)]


def counters(tick):
    return ((16380 + tick % 1200) % 16384, 8000 + tick % 1000)


def generate(path, minutes):
    """20 Hz software stream, board clock reset and a later, separate connection."""
    count = minutes * 1200
    chunk = bytearray()
    origin = datetime(2000,1,1,tzinfo=timezone.utc)
    host_s = 0.
    with path.open("wb") as f:
        def emit(**event):
            timestamp = (origin+timedelta(seconds=host_s)).isoformat(timespec="milliseconds")
            f.write(json.dumps(dict(timestamp=timestamp,elapsed_s=host_s,**event),separators=(",",":")).encode()+b"\n")
        def flush():
            if chunk:
                emit(event="rx", base64=b64encode(chunk).decode())
                chunk.clear()
        def connect():
            emit(event="open", port="loop://", source="software_loopback", baud=115200, receive_only=True)
        connect()
        for i in range(count):
            host_s = i/20
            begin = 3 * count // 4 if i >= 3 * count // 4 else count // 2 if i >= count // 2 else 0
            if i == 3 * count // 4:
                flush()
                emit(event="closed")
                connect()
            tick = i-begin
            if 400 <= tick < 420:
                continue
            raw1,raw2 = counters(tick)
            def axis(raw, ok=True):
                return dict(raw=raw, deg=round(raw*360/16384, 4), ok=ok, i2c_status=0 if ok else 4)
            frame = dict(source="r2_mt6701", ms=tick*50, J1=axis(raw1), J2=axis(raw2, tick!=900))
            chunk.extend(json.dumps(frame, separators=(",", ":")).encode()+b"\n")
            if tick == 240:
                frame["J2"] = axis(raw2+1)
                chunk.extend(json.dumps(frame, separators=(",", ":")).encode()+b"\n")
            if len(chunk) > 3500:
                # A device line can span arbitrary serial reads.
                last = chunk.pop()
                flush()
                chunk.append(last)
        flush()
        emit(event="closed")


def bench(path):
    from headless_soak import resources
    from studio.encoder_pose import read_capture
    before = resources()
    started = perf_counter()
    sections = read_capture(path)
    elapsed = perf_counter()-started
    loaded = resources()
    assert len(sections) == 3
    stamp = perf_counter()
    for i in range(2000):
        sec = sections[i%3]
        row,_ = sec.at(sec.times[(i*7393)%len(sec.times)])
        assert row is not None
    seeks_ms = (perf_counter()-stamp)*1000
    result = {"frames": [len(s.times) for s in sections], "bytes": path.stat().st_size,
              "load_s": round(elapsed, 3),
              "private_growth_mib": round(loaded["private_mib"]-before["private_mib"], 2),
              "peak_rss_above_initial_mib": round(loaded["peak_rss_mib"]-before["rss_mib"], 2),
              "2000_seeks_ms": round(seeks_ms, 2)}
    started = perf_counter()
    del row,sec,sections
    result["release_ms"] = round((perf_counter()-started)*1000, 2)
    return result


def check_fields():
    from studio.board_feedback import merge_duplicate, parse_mt6701, raw_reading
    from studio.encoder_samples import EncoderSamples
    good = dict(ok=True, raw=1024, deg=22.5, i2c_status=0)
    alterations = [{}, {"ok":False,"i2c_status":-1}, {"deg":21}, {"ms":0},
                   {"saturated":True}, {"saturated":False}, {"saturated":42},
                   {"i2c_status":None}, {"i2c_status":255}, {"i2c_status":256}, None]
    store = EncoderSamples(merge_same_time=True)
    originals = []
    for i,change in enumerate(alterations):
        message = dict(source="r2_mt6701", ms=i*50, J1=good)
        if change is not None:
            message["J2"] = dict(good,**change)
        ms,axes = parse_mt6701(json.dumps(message))
        row = dict(time=ms/1000, joints={}, contacts=None, encoders=axes)
        store.append_frame(row["time"],axes)
        originals.append(row)
    last = originals[-1]
    _, repeated = parse_mt6701(json.dumps(dict(source="r2_mt6701",ms=ms,J1=good,J2=good)))
    store.append_frame(last["time"],repeated)
    merge_duplicate(last["encoders"],repeated)
    assert store[:] == originals
    assert all(raw_reading(a,n)==raw_reading(b,n) for a,b in zip(store,originals) for n in ("J1","J2"))
    return len(originals)


def check_gap_plot(path):
    from PySide6.QtGui import QImage
    from studio.workbench_runs import analyze, read_serial_segments, TrackingPlot
    segment = read_serial_segments(path)[0]
    # The ordinary analysis keeps the two physical RX lines at the repeated stamp.
    assert segment.samples.times.count(12.) == 2
    result = analyze(segment, "J2", "J2_mt6701")
    result.points[:] = [p for p in result.points if 19 <= p["t"] <= 22]
    segment.alerts.clear()
    plot = TrackingPlot()
    plot.resize(720, 280)
    plot.set_data(result, None)
    image = plot.grab().toImage().convertToFormat(QImage.Format_RGBA8888)
    rect, ratio = plot.plot_rect(), image.devicePixelRatio()
    def green(t0, t1):
        def x(t):
            return round((rect.left()+rect.width()*(t-plot.t0)/(plot.t1-plot.t0))*ratio)
        count = 0
        for xx in range(x(t0), x(t1)):
            for yy in range(round(rect.top()*ratio)+1, round(rect.bottom()*ratio)):
                color = image.pixelColor(xx, yy)
                count += color.green()>color.red()+40 and color.green()>color.blue()+25
        return count
    pixels = {"before":green(19.1,19.8), "inside":green(20.15,20.85), "after":green(21.2,21.8)}
    assert pixels["before"] and pixels["after"] and pixels["inside"]==0, pixels
    # Three valid but isolated samples should leave dots, with no line between them.
    result.points[:] = [p for p in result.points if p["t"] in (19.2,21.0,21.8)]
    plot.set_data(None,None)
    plot.set_data(result,None)
    image = plot.grab().toImage().convertToFormat(QImage.Format_RGBA8888)
    pixels["isolated_midpoint"] = green(20.98,21.02)
    assert pixels["isolated_midpoint"] and green(20.15,20.85)==0
    plot.close()
    return pixels


def check_gui(folder):
    from PySide6 import QtCore as C, QtWidgets as W
    from studio.encoder_live import DEMO_AXES
    from studio.project import Project
    from studio.ui import MainWindow

    app = W.QApplication([])
    app.setQuitOnLastWindowClosed(False)
    assert app.platformName()=="windows"
    project = Project.open(ROOT/"examples/V2_J1_J2").save_as(folder/"临时双轴")
    host = MainWindow(project)
    host.show()
    host.display_timer.stop()
    dock = host.show_tool("cspace")
    dock.encoder_action.setChecked(True)
    enc = host.show_tool("encoder_live")
    enc.timer.stop()
    def wait_for(predicate):
        loop = C.QEventLoop()
        timeout = C.QTimer(singleShot=True)
        timeout.timeout.connect(loop.quit)
        poll = C.QTimer(interval=10)
        poll.timeout.connect(lambda:loop.quit() if predicate() else None)
        timeout.start(20000)
        poll.start()
        loop.exec()
        poll.stop()
        timeout.stop()
        assert predicate(), enc.notice.text()
    wait_for(lambda:dock.exposed and enc.isVisible())
    host._display()
    initial = host.session.engine.data.qpos.tobytes()

    def check_point(ms, status="fresh"):
        enc.slider.setValue(ms)
        enc._display()
        host._display()
        assert enc.observation.status==status, (ms,enc.observation)
        if status!="fresh":
            assert dock.view.encoder is None and host.tip_drag.encoder is None
            assert enc.sample["observed_xyz"] is None
            if status=="partial":
                assert set(enc.sample["angles"])=={"J1"}
            return
        assert enc.observation.board_ms==ms
        ticks = ms//50
        raw = counters(ticks)
        expected = [30+(raw[0]-16380)%16384*360/16384, 95-(raw[1]-8000)*360/16384]
        assert dock.view.encoder is not None, dock.encoder_info.text()
        for name,q,angle in zip(dock.names,dock.view.encoder,expected):
            assert abs(degrees(q)-angle)<1e-8 and host.tip_drag.encoder[0][name]==q
            delta = angle-degrees(host.session.joints()[name]["value"])
            assert abs(delta-enc.sample["delta_deg"][name])<1e-8
            assert f"Δ{name} {delta:+.2f}°" in dock.encoder_info.text()
        return dict(ms=ms, measured_deg=expected, delta_deg=enc.sample["delta_deg"])

    with patch("serial.serial_for_url",side_effect=AssertionError("历史 RX 不应打开串口")):
        try:
            # Replace a running long import. Completion of the cancelled worker cannot
            # install its previous source, calibration or positions.
            enc.load(folder/"long.jsonl")
            wait_for(lambda:enc.loader is not None and enc.loader.isRunning())
            enc.load(folder/"short.jsonl")
            wait_for(lambda:bool(enc.sections) and enc.path==folder/"short.jsonl" and not enc.capture_jobs)
            assert [len(s.rows) for s in enc.sections]==[1180,580,580] and not enc.axes
            intervals = []
            def tick():
                intervals.append(perf_counter())
            pulse = C.QTimer(timerType=C.Qt.PreciseTimer,interval=15)
            pulse.timeout.connect(tick)
            enc.load(folder/"long.jsonl")
            tick()
            pulse.start()
            wait_for(lambda:bool(enc.sections) and enc.path==folder/"long.jsonl" and not enc.capture_jobs)
            pulse.stop()
            tick()
            gaps = [1000*(b-a) for a,b in zip(intervals,intervals[1:])]
            assert len(gaps)>8 and max(gaps)<500, gaps
            assert "板时钟回跳" in enc.sections[0].reason and "串口" in enc.sections[1].reason
            assert not enc.axes
            enc.axes = dict(DEMO_AXES)
            good = check_point(5000)
            check_point(12000,"partial")   # Conflicting repeat in J2, J1 still valid.
            enc.slider.setValue(20075)     # 125 ms inside the explicit 150 ms hold window.
            enc._display()
            assert enc.observation.board_ms==19950 and enc.observation.status=="fresh"
            assert "125 ms" in enc.clock.text() and "沿用" in enc.observation.detail
            check_point(20300,"stale")     # No original board samples between 19.95 and 21.00.
            recovered = check_point(21000)
            check_point(45000,"partial")   # Original I²C error in J2.
            for i in (1,2):
                enc.segments.setCurrentIndex(i)
                host._display()
                assert not enc.axes and dock.view.encoder is None and host.tip_drag.encoder is None
                enc.axes = dict(DEMO_AXES)
                check_point(100)
            before = perf_counter()
            enc.disconnect_input()
            disconnected_ms = (perf_counter()-before)*1000
            host._display()
            assert dock.view.encoder is None and host.tip_drag.encoder is None
            assert host.session.engine.data.qpos.tobytes()==initial
            pixels = check_gap_plot(folder/"short.jsonl")
            return {"history_good":good,"recovered":recovered,"board_segments":3,
                    "timer_ticks_during_2h_import":len(gaps),"max_event_gap_ms":round(max(gaps),2),
                    "disconnect_ms":round(disconnected_ms,2),"gap_plot_green_pixels":pixels,
                    "late_cancelled_result_discarded":True,"reset_cleared_calibration":True,
                    "simulation_unchanged":True,"hardware_ports_opened":0}
        finally:
            host.close()


def suite():
    from portable_gui_launcher import PrivateDesktop
    with TemporaryDirectory(prefix="编码器长 RX ") as tmp:
        folder = Path(tmp)
        sources = {}
        evidence = {}
        for key,minutes in (("short",2),("long",120)):
            path = folder/(key+".jsonl")
            generate(path,minutes)
            with path.open("rb") as f:
                sources[key] = file_digest(f,"sha256").hexdigest()
            output = subprocess.check_output([sys.executable,"-B","-X","utf8",HERE,"--bench",path],encoding="utf8")
            evidence[key]=json.loads(output)
        env=dict(os.environ,QT_QPA_PLATFORM="windows",ARMSTUDIO_SETTINGS_DIR=str(folder/"设置"))
        with PrivateDesktop() as desktop:
            desktop.start(sys.executable,["-B","-X","utf8",HERE,"--worker",folder],folder,env)
            assert desktop.kernel.WaitForSingleObject(desktop.proc,90000)==0, "私有桌面操作超时"
            code=wt.DWORD()
            desktop.kernel.GetExitCodeProcess(desktop.proc,ct.byref(code))
            desktop.kernel.CloseHandle(desktop.proc)
            desktop.proc=None
        output=(folder/"gui.json").read_text("utf8")
        assert code.value==0,output
        for key,original in sources.items():
            with (folder/(key+".jsonl")).open("rb") as f:
                assert file_digest(f,"sha256").hexdigest()==original
        return {"source":"软件生成 r2_mt6701 JSON，20 Hz，无实体编码器", "unchanged_sha256":sources,
                "roundtrip_protocol_cases":check_fields(),
                **evidence,"native_ui":json.loads(output)}


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--make", type=Path)
    parser.add_argument("--minutes", type=int, default=120)
    parser.add_argument("--bench", type=Path)
    parser.add_argument("--worker", type=Path,help=argparse.SUPPRESS)
    parser.add_argument("--report", type=Path)
    args=parser.parse_args()
    if args.make:
        generate(args.make, args.minutes)
    elif args.bench:
        print(json.dumps(bench(args.bench)))
    elif args.worker:
        try:
            (args.worker/"gui.json").write_text(json.dumps(check_gui(args.worker),ensure_ascii=False),"utf8")
        except BaseException:
            (args.worker/"gui.json").write_text(traceback.format_exc(),"utf8")
            raise
    else:
        text=json.dumps(suite(),ensure_ascii=False,indent=2)+"\n"
        if args.report:
            args.report.write_text(text,"utf8")
        print(text)
