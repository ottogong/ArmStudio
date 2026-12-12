"""用同一份实际软件回环录制与独立可算的夹具，验证当时观察、缺测、异步与只读入口。"""
import argparse
import csv
from hashlib import sha256
import json
from math import isclose, sqrt
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
from studio.encoder_history import read, export_csv
from studio.encoder_history_ui import EXAMPLE


def write(path, events):
    path.write_text("".join(json.dumps(item,ensure_ascii=False)+"\n" for item in events),encoding="utf8")


def event(host, ms, sim, observed, *, segment=1, status="fresh", age=.02, reason=None):
    angles = dict(J1=10.,J2=20.)
    return dict(event="encoder_observation", elapsed_s=host, board_ms=ms, age_s=age, sim_s=sim,
                status=status, segment=segment, sim_deg=angles, observed_deg=observed,
                delta_deg={n:v-angles[n] for n,v in observed.items()}, reasons=reason or {})


def rejection(fn, needle):
    try:
        fn()
    except (ValueError, OSError) as exc:
        assert needle in str(exc), str(exc)
    else:
        raise AssertionError(f"应拒绝 {needle}")


def independent(folder):
    start = dict(event="open",source="software_loopback",port="loop://")
    rows = [event(.02,100,5.,dict(J1=13.,J2=16.)),
            event(.04,100,5.,dict(J1=14.),status="partial",reason={"J2":"读数无效"}),
            event(.40,100,5.,{},status="stale",age=.38,reason={"J1":"断流","J2":"断流"}),
            event(.50,2,5.4,dict(J1=12.),segment=2),
            event(.52,4,.04,dict(J1=12.,J2=22.),segment=2),
            event(.52,4,.04,dict(J1=13.,J2=23.),segment=2),
            event(.60,1,.08,dict(J1=14.,J2=24.),segment=2)]
    path = folder/"刻度与缺测.jsonl"
    write(path,[start,*rows,{"event":"closed"},start,rows[0],{"event":"closed"}])
    secs = read(path)
    assert [s.begins for s in secs] == ["连接开始","板段改变","仿真时钟回跳","板时钟回跳","连接开始"]
    assert secs[0].times == [.02,.04,.4] and secs[2].times == [.52,.52]
    (n,rms,peak),(n2,rms2,peak2) = secs[0].stats
    assert (n,peak,n2,rms2,peak2) == (2,1,1,4.,0) and isclose(rms,sqrt(12.5))
    assert secs[0].rows[1].axes[1].delta is None and secs[0].rows[1].axes[1].reason == "读数无效"
    assert secs[0].rows[2].axes[0].delta is None
    target = folder/"只读导出.csv"
    export_csv(target,secs)
    with target.open(encoding="utf-8-sig",newline="") as stream:
        exported=list(csv.DictReader(stream))
    assert len(exported)==16 and exported[2]["board_ms"]=="100" and exported[3]["observed_deg"]==""
    assert exported[3]["sim_deg"]=="20.0" and exported[3]["delta_deg"]=="" and exported[3]["reason"]=="读数无效"
    original = target.read_bytes()
    rejection(lambda:export_csv(target,secs), "存在")
    assert target.read_bytes()==original
    cancelled = folder/"取消.csv"
    rejection(lambda:export_csv(cancelled,secs,lambda:True), "取消")
    assert not cancelled.exists()
    bad = folder/"异常.jsonl"
    for key,value in (("sim_s",float("nan")),("board_ms",True),("observed_deg",["J1"]),
                      ("delta_deg",{"J1":6.}),("reasons",{"J1":"断流"}),("elapsed_s",-.2),("status","other")):
        write(bad,[start,dict(rows[0],**{key:value})])
        rejection(lambda:read(bad),"第 2 行")
    write(bad,[start,rows[1],rows[0]])
    rejection(lambda:read(bad),"时刻倒退")
    truncated = folder/"录制异常中断.jsonl"
    write(truncated,[start,rows[0],{"event":"error","message":"夹具断开"},{"event":"closed"}])
    assert "夹具断开" in read(truncated)[0].ends
    write(truncated,[start,rows[0]])
    assert "未见 closed" in read(truncated)[0].ends
    return path, dict(segments=[s.begins for s in secs], first_rms_deg=[rms,rms2],
                      first_valid=[n,n2],csv_rows=len(exported),repeated_board_and_host_kept=True)


def actual():
    raw = [json.loads(s) for s in EXAMPLE.read_text("utf8").splitlines()]
    observations = [r for r in raw if r["event"]=="encoder_observation"]
    sec, = read(EXAMPLE)
    assert len(sec.rows)==len(observations)==22 and any(r["status"]=="stale" for r in observations)
    summary = {}
    for i,name in enumerate(("J1","J2")):
        valid = [r["delta_deg"][name] for r in observations if name in r["delta_deg"]]
        count,rms,peak = sec.stats[i]
        assert count == len(valid) and isclose(rms,sqrt(sum(x*x for x in valid)/count))
        assert abs(sec.rows[peak].axes[i].delta) == max(map(abs,valid))
        for r,recorded in zip(sec.rows,observations):
            axis = r.axes[i]
            assert (axis.sim,axis.observed,axis.delta,r.host) == (
                recorded["sim_deg"][name],recorded["observed_deg"].get(name),recorded["delta_deg"].get(name),recorded["elapsed_s"])
        summary[name] = dict(valid=count,rms_deg=rms,peak_deg=max(map(abs,valid)),peak_host_s=sec.rows[peak].host)
    return dict(source=sec.source,port=sec.port,observation_events=len(sec.rows),axes=summary,
                sha256=sha256(EXAMPLE.read_bytes()).hexdigest())


def dense(folder):
    count = 20_000
    path = folder/"多观察.jsonl"
    with path.open("w", encoding="utf8") as out:
        out.write('{"event":"open","source":"software_loopback","port":"loop://"}\n')
        squares = 0.
        for i in range(count):
            d = (i % 19)-9 if i!=12345 else 47.
            squares += d*d
            row = event(i*.01,i*10,1.,{"J1":10.+d,"J2":20.})
            out.write(json.dumps(row)+"\n")
        out.write('{"event":"closed"}\n')
    t = monotonic()
    section, = read(path)
    measured = section.stats[0]
    assert measured[0]==count and measured[2]==12345 and isclose(measured[1],sqrt(squares/count))
    assert 12345 in section.display and len(section.display)<=1154
    return dict(original=count,screen_points=len(section.display),peak_index=12345,rms_deg=measured[1],
                read_and_statistics_wall_s=round(monotonic()-t,3))


def desktop(folder, fixture, screenshot):
    os.environ["ARMSTUDIO_SETTINGS_DIR"] = str(folder/"设置")
    os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
    from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
    from PySide6.QtTest import QTest
    from checks.desktop import await_condition as wait
    from studio.experiment_movie import _film_font
    from studio.example_workspace import copy_template
    from studio.ui import MainWindow
    app = W.QApplication.instance() or W.QApplication([])
    font = app.font()
    font.setFamily(_film_font(app))
    app.setFont(font)
    project = copy_template(APP/"examples/V2_J1_J2",folder/"个人工程")
    host = MainWindow(project)
    host.show()
    def open_file(button,p):
        with patch.object(W.QFileDialog,"getOpenFileName",return_value=(str(p),"")):
            button.click()
    def saved(screen):
        return [[v.text() for v in screen.cells[n]] for n in ("J1","J2")]
    try:
        with (patch("serial.serial_for_url",side_effect=AssertionError("不应访问串口")) as serial,
              patch("studio.encoder_live_widgets.comports",side_effect=AssertionError("不应枚举设备")) as enumerate_ports):
            host.findChild(G.QAction,"action_encoder_live").trigger()
            win=host.workbenches["encoder_live"]
            win.observation_btn.click()
            view = win.recorded_view
            view.example.click()
            wait(lambda: view.job is None and view.path==EXAMPLE,"样例未载入")
            view.peak.click()
            j1 = saved(view)
            sim_before = host.session.joints()["J1"]["value"]
            host.session.set_target("J1",.2)
            host.session.wait(.5)
            sim_after = host.session.joints()["J1"]["value"]
            QTest.qWait(90)
            assert abs(sim_after-sim_before)>.02 and saved(view)==j1 and view.clock.text().find("仿真 0.000000")>=0
            assert view.plot.discrete and not win.source and win.overlay() is None
            view.mode.setCurrentIndex(1)
            view.axis.setCurrentIndex(1)
            view.peak.click()
            if screenshot:
                assert view.grab().save(str(screenshot))
            open_file(view.open_button,fixture)
            wait(lambda: view.job is None and view.path==fixture,"独立夹具未载入")
            view.part.setValue(1)
            view.position.setValue(2)
            assert saved(view)[1] == ["20.000","—","—","读数无效"]
            view.slider.setValue(view.slider.maximum())
            assert "断流" in view.clock.text()
            view.part.setValue(3)
            view.position.setValue(2)
            assert view.plot.row==1 and saved(view)[0][2]=="3.000"
            csv_file=folder/"窗口导出.csv"
            with patch.object(W.QFileDialog,"getSaveFileName",return_value=(str(csv_file),"")):
                view.export_button.click()
            wait(lambda:view.job is None and csv_file.is_file(),"导出失败")
            open_file(view.open_button,APP/"assets/telemetry/r2-loopback.jsonl")
            wait(lambda:view.job is None,"旧记录未返回")
            assert "没有 encoder_observation" in view.notice.text() and view.path==fixture
            open_file(view.open_button,folder/"异常.jsonl")
            wait(lambda:view.job is None,"坏记录未返回")
            assert "第 3 行" in view.notice.text() and view.path==fixture

            big=folder/"大日志.jsonl"
            raw=EXAMPLE.read_bytes().splitlines(keepends=True)
            rx=next(s for s in raw if json.loads(s)["event"]=="rx")
            with big.open("wb") as stream:
                stream.write(raw[0])
                for j in range(100):
                    stream.write(rx*1000)
                stream.writelines(raw[1:])
            counts=[]
            timer=C.QTimer(win)
            timer.setInterval(10)
            timer.timeout.connect(lambda:counts.append(monotonic()))
            timer.start()
            open_file(view.open_button,big)
            wait(lambda:len(counts)>=3,"读取大文件时 UI 未响应")
            assert view.job is not None
            view.cancel.click()
            wait(lambda:view.job is None,"后台未取消")
            assert "取消" in view.notice.text() and view.path==fixture
            # 原始 RX 走原板帧后台解码，取消后其结果不能覆盖当前来源。
            counts.clear()
            open_file(win.history,big)
            wait(lambda:len(counts)>=3,"板帧解码时 UI 未响应")
            assert win.loader is not None
            start=monotonic()
            win.clear_btn.click()
            cancel_ms=round((monotonic()-start)*1000,1)
            wait(lambda:not win.capture_jobs,"未取消原始 RX 解码")
            assert not win.sections and win.loader is None
            timer.stop()
            open_file(win.history,EXAMPLE)
            wait(lambda:bool(win.sections),"原始 RX 读取失败")
            win.observation_btn.click()
            wait(lambda:view.job is None and view.path==EXAMPLE,"从原始 RX 未能定位同一份当时观察")
            assert not win.axes and win.overlay() is None and view.section.stats[0][0]==21
            assert not serial.called and not enumerate_ports.called
            return dict(platform=app.platformName(),scale=view.devicePixelRatioF(),device_opens=0,port_enumerations=0,
                        live_j1_before_after_rad=[sim_before,sim_after],original_observation_unchanged=True,
                        large_file_bytes=big.stat().st_size,raw_cancel_button_ms=cancel_ms,
                        observation_and_raw_cancelled=True,old_rx_and_bad_file_preserved_previous_view=True)
    finally:
        host.close()


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--report",type=Path)
    p.add_argument("--screenshot",type=Path)
    args=p.parse_args()
    with TemporaryDirectory(prefix="arm-encoder-history-") as temp:
        folder=Path(temp)
        fixture, synthetic=independent(folder)
        results=dict(software_loopback=actual(),fixture=synthetic,dense_fixture=dense(folder),
                     window=desktop(folder,fixture,args.screenshot))
    data=json.dumps(results,ensure_ascii=False,indent=2)
    if args.report:
        args.report.write_text(data+"\n",encoding="utf8")
    print(data)


if __name__=="__main__":
    main()
