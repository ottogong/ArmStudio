"""检验构型图的第二条只读折线。使用已知交叠区的合成几何，独立核对图像与选点。"""
import argparse
import json
import os
from pathlib import Path
import sys
from time import perf_counter

import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtTest import QTest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.cspace_view import ALTERNATE, ENCODER, PLAN, ConfigSpaceView


def exercise(image):
    view=ConfigSpaceView()
    canvas=view.canvas
    view.resize(570,370)
    view.show()
    QTest.qWait(30)
    view.configure(("J2","J1"),((.25,2.35),(-1.15,1.05)))
    view.history.setChecked(False)
    selected=[]
    view.picked.connect(lambda *q:selected.append(q))
    t=np.linspace(0,1,12001)
    primary=np.column_stack((.48+1.62*t,-.84+1.18*t))
    other=primary.copy()
    separate=(t>.42)&(t<.95)
    other[separate,1]+=.58*np.sin(np.pi*(t[separate]-.42)/.53)**2
    def rgb():
        shot=canvas.grab().toImage().convertToFormat(G.QImage.Format_RGBA8888)
        return np.frombuffer(shot.constBits(),dtype=np.uint8).reshape(shot.height(),shot.width(),4)[:,:,:3].copy()
    def mask(pixels,color):
        return np.max(abs(pixels.astype(int)-G.QColor(color).getRgb()[:3]),axis=2)<28
    def device(q):
        # Independent data-to-pixel transform: horizontal J2, upward J1.
        r=canvas.plot_rect()
        ratio=canvas.devicePixelRatioF()
        return (round((r.left()+(q[0]-.25)/2.10*r.width())*ratio),
                round((r.bottom()-(q[1]+1.15)/2.20*r.height())*ratio))
    def hits(m,route,width):
        count=0
        for q in route:
            x,y=device(q)
            count+=bool(m[y-width:y+width+1,x-width:x+width+1].any())
        return count
    def absent():
        assert not view.alternate and view.alternate_cursor is None
        assert canvas.alternate_path is None and canvas.alternate_rect is None
        assert not any(code=="alternate" for code,_ in canvas.legend_items())
        # Native ClearType glyph edges outside the plot can match the brown line's
        # antialiasing tolerance. Verify geometry inside the plot and legend keys separately.
        r=canvas.plot_rect()
        d=canvas.devicePixelRatioF()
        pixels=mask(rgb(),ALTERNATE)
        assert not pixels[round(r.top()*d)+2:round(r.bottom()*d)-2,
                          round(r.left()*d)+2:round(r.right()*d)-2].any()
    try:
        view.set_plan(primary)
        cursor=8000
        view.set_cursor(primary[cursor])
        view.set_live(primary[0],primary[-1],0.)
        view.set_encoder((.82,-.25),True)
        base=(view.planned,view.feedback,view.target,view.cursor,view.encoder,tuple(view.trace))
        view.set_alternate_cursor(other[cursor])
        absent()
        view.set_alternate(other,"比较路线")
        view.set_alternate_cursor(other[cursor])
        pixels=rgb()
        assert not selected and (view.planned,view.feedback,view.target,view.cursor,view.encoder,tuple(view.trace))==base
        assert ("alternate","比较路线") in canvas.legend_items()
        brown,navy=mask(pixels,ALTERNATE),mask(pixels,PLAN)
        both=primary[300:4500:20]
        # On exact overlap the dashed brown leaves the main solid blue visible through the gaps.
        overlap=[hits(m,both,1) for m in (brown,navy)]
        assert min(overlap)>23,overlap
        branch=other[6550:10000:25]
        assert hits(brown,branch,2)>50
        assert hits(brown,primary[6550:10000:25],2)<5
        assert hits(mask(pixels,ENCODER),[view.encoder],10)==1
        x,y=device(other[cursor])
        radius=round(12*canvas.devicePixelRatioF())
        with_cursor=brown[y-radius:y+radius+1,x-radius:x+radius+1].copy()
        if image:
            assert view.grab().save(str(image))
        cached=canvas.alternate_path
        view.set_alternate_cursor(None)
        plain=mask(rgb(),ALTERNATE)[y-radius:y+radius+1,x-radius:x+radius+1]
        added=int(np.count_nonzero(with_cursor & ~plain))
        assert added>15,added
        times=[]
        for i in range(45):
            view.set_alternate_cursor(other[(127*i+15)%len(other)])
            start=perf_counter()
            canvas.grab()
            times.append((perf_counter()-start)*1000)
            assert canvas.alternate_path is cached
        # Reinstalling equal geometry gives the same cached path, including when supplied as new arrays.
        view.set_alternate(other.copy(),"比较路线")
        canvas.grab()
        assert canvas.alternate_path is cached
        before_pick=canvas.fixed_source()
        view.constraint.setCurrentIndex(1)
        QTest.mouseClick(canvas,C.Qt.LeftButton,pos=canvas.pixel((1.63,.13)).toPoint())
        assert len(selected)==1 and selected[0][0]==before_pick[0] and abs(selected[0][1]-.13)<.02
        assert view.encoder==base[4] and (view.feedback,view.target)==base[1:3]

        view.resize(278,236)
        QTest.qWait(25)
        view.set_alternate(other,"用于窄栏的长名称 · "+"另一条路线"*12)
        small=canvas.plot_rect()
        assert not canvas.grab().isNull() and canvas.alternate_path is not cached and small.height()>40
        entries,height=canvas.legend()
        keys=[item for item in entries if item[0]=="alternate"]
        assert len(keys)==1 and keys[0][1]!=view.alternate_label
        assert all(x+18+canvas.fontMetrics().horizontalAdvance(label)<=canvas.width()
                   for _,label,x,_ in entries)
        assert small.bottom()<canvas.height()-height-7
        view.set_alternate(other[:8],"短线")
        assert canvas.alternate_path is None and view.alternate_cursor is None
        view.set_plan(primary[::200])
        absent()
        # A missing sample splits the geometry. A straight connection here would invent an observation.
        left,right=(.5,-.54),(1.9,.84)
        isolated=(.63,.59)
        view.set_alternate([left,(.6,-.44),None,isolated,None,(1.8,.74),right])
        assert hits(mask(rgb(),ALTERNATE),[(1.2,.15)],3)==0
        assert hits(mask(rgb(),ALTERNATE),[isolated],3)==1
        view.set_alternate_cursor(left)
        view.configure(("J1","J2"),((-1.15,1.05),(.25,2.35)))
        absent()
        view.set_alternate([(.2,.9),(.4,1.3)])
        view.set_recorded([(.2,.9),(.4,1.3)])
        view.set_alternate([(.3,.6),(.8,1.9)])
        view.set_alternate_cursor((.3,.6))
        absent()
        return dict(source="合成几何绘图验收",axis_order=["J2","J1"],points_per_curve=len(t),
                    overlap_pixel_probes=len(both),overlap_brown_probes=overlap[0],overlap_blue_probes=overlap[1],
                    cursor_added_pixels=added,cached_cursor_draws=len(times),
                    p95_draw_ms=round(float(np.percentile(times,95)),2),narrow_window=[278,236],
                    narrow_plot_height=small.height(),missing_sample_break=True,picking_unchanged=True,
                    clear_on_plan_or_model_or_replay=True,device_scale=canvas.devicePixelRatioF())
    finally:
        view.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report",type=Path)
    parser.add_argument("--image",type=Path)
    args=parser.parse_args()
    os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
    os.environ.setdefault("QT_SCALE_FACTOR","1.5")
    app=W.QApplication([])
    if os.name=="nt" and app.platformName()=="offscreen":
        G.QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"])/"Fonts"/"msyh.ttc"))
        app.setFont(G.QFont("Microsoft YaHei UI",10))
    report=json.dumps(exercise(args.image),ensure_ascii=False,indent=2)
    if args.report:
        args.report.write_text(report+"\n","utf8")
    print(report)
