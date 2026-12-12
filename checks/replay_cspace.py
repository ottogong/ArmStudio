"""Click archived joint feedback, compare the original command and export the real time series."""
import argparse
import csv
from hashlib import sha256
import json
from math import radians
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic,sleep

import numpy as np
from PySide6 import QtCore as C,QtWidgets as W
from PySide6.QtTest import QTest
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.control import Session
from studio.motion_replay import start_metadata,motion_sample
from studio.project import Project
from studio.recorded_cspace import RecordedTrace
from studio.workbench_replay import MotionReplayWindow


def make_record(project):
    log=project.root/"runs"/"双轴原始反馈.jsonl"
    log.parent.mkdir(parents=True,exist_ok=True)
    def row(s):
        st=s.state()
        return dict(event="sample",t=st["time"],**st,**motion_sample(s.engine))
    data=[]
    with Session(project,render=False) as s:
        data.append(dict(event="start",script="两轴复验",**start_metadata(s.engine,log)))
        for fragment in range(2):
            if fragment:
                s.reset()
                data.append(dict(event="reset",t=0.))
            data.append(row(s))
            s.schedule([(.6,{"J1":radians(72),"J2":radians(95)}),(.95,{"J1":radians(54),"J2":radians(125)})])
            s.start()
            for i in range(600):
                s.step()
                if i%5==4:
                    r=row(s)
                    if 15<i<50 and fragment:
                        del r["joints"]["J1"]["target"]  # legacy observation lacking this channel.
                    data.append(r)
    log.write_text("".join(json.dumps(r,ensure_ascii=False)+"\n" for r in data),"utf8")
    return log,data


def run(folder,image):
    p=Project.open(ROOT/"examples/V2_J1_J2").save_as(folder/"原工程")
    log,rows=make_record(p)
    fingerprint=sha256(log.read_bytes()).hexdigest()
    win=MotionReplayWindow(p)
    win.resize(1110,780)
    win.show()
    app=W.QApplication.instance()
    def until(f):
        end=monotonic()+15
        while not f():
            app.processEvents()
            sleep(.008)
            assert monotonic()<end,win.message.text()
    try:
        win.load(log)
        until(lambda:win.replay and win.loader is None)
        win.select_segment(0)
        panel=win.cspace
        win.info_tabs.setCurrentWidget(panel)
        until(lambda:panel.trace is not None)
        r=panel.trace
        assert r.actual.shape==(121,2) and r.commands.shape==(121,2)
        primary=[row for row in rows if row.get("event")=="sample"][:121]
        assert panel.view.limits!=r.limits
        panel.zoom.setChecked(False)
        assert panel.view.limits==r.limits
        panel.zoom.setChecked(True)
        for i,row in enumerate(primary):
            assert r.times[i]==row["t"] and np.array_equal(r.tips[i],row["tip"]["pos"])
            assert np.array_equal(r.actual[i],row["qpos"][:2])
            assert np.array_equal(r.commands[i],[row["joints"][n]["target"] for n in r.names])
        probe=62
        a,b=r.actual[probe]
        panel.picked(a,b)
        assert win.index==probe and win.time_s==r.times[probe]
        # Real Qt click chooses the nearest recorded pose. Pixel rounding may select a neighbor.
        pt=panel.view.canvas.pixel((a,b)).toPoint()
        QTest.mouseClick(panel.view.canvas,C.Qt.LeftButton,pos=pt)
        expected=r.nearest(panel.view.canvas.angles(C.QPointF(pt),panel.view.canvas.plot_rect()),r.times[probe])
        assert win.index==expected
        win.seek_time(float(r.times[70]+.003))
        assert panel.view.feedback==tuple(r.actual[70]) and win.time_s>r.times[70]
        if image:
            app.processEvents()
            assert win.grab().save(str(image))
        # Repeated poses use the closest recorded time on ties, including within a long hold.
        toy=RecordedTrace(("a","b"),((0,1),(0,1)),np.array([0.,.1,2.,2.1]),
               np.array([[.2,.8],[.3,.6],[.2,.8],[.3,.6]]),np.ones((4,2)),np.zeros((4,3)))
        assert toy.nearest((.2,.8),1.9)==2 and None in toy.drawn(toy.actual)
        win.select_segment(1)
        until(lambda:panel.trace is not None and panel.source[1]==1)
        r=panel.trace
        assert np.isnan(r.commands[:,0]).sum()==7
        assert None in r.drawn(r.commands)
        dst=folder/"历史构型.csv"
        r.export(dst)
        records=list(csv.DictReader(dst.read_text("utf-8-sig").splitlines()))
        assert len(records)==121 and sum(row["J1_target_rad"]=="" for row in records)==7
        assert sha256(log.read_bytes()).hexdigest()==fingerprint
        return dict(platform=app.platformName(),scale=win.devicePixelRatioF(),segments=2,frames_per_segment=121,
                    selected_original_index=expected,all_rows_match_archive=True,missing_target_rows=7,
                    time_gap_not_connected=True,playback_interpolation_uses_previous_observation=True,
                    repeated_pose_nearest_time=True,csv_rows=len(records),log_unchanged=True,
                    hardware=False)
    finally:
        win.close()
        app.processEvents()


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--report",type=Path)
    p.add_argument("--image",type=Path)
    args=p.parse_args()
    with TemporaryDirectory(prefix="ArmStudio 构型回放 ") as td:
        folder=Path(td)
        os.environ["ARMSTUDIO_SETTINGS_DIR"]=str(folder/"设置")
        app=W.QApplication([])
        app.setQuitOnLastWindowClosed(False)
        out=json.dumps(run(folder,args.image),indent=2)
        if args.report:
            args.report.write_text(out+"\n","utf8")
        print(out)
