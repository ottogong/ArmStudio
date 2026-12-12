"""Exercise breakpoint image selection, bounded transfer and Qt pixel interpretation."""
from pathlib import Path
import sys

import numpy as np
from PySide6.QtWidgets import QApplication

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from studio.debug_frame import encode_frame_preview, MAX_WIDTH, MAX_HEIGHT
from studio.debug_preview import DebugImageView


class Trap:
    def __repr__(self): raise AssertionError('repr called')
    def __str__(self): raise AssertionError('str called')
    def __array__(self, *args): raise AssertionError('array conversion called')
    def __getattribute__(self, key): raise AssertionError('custom attribute inspected')


class TrapArray(np.ndarray):
    def __getitem__(self,key): raise AssertionError('custom array indexed')


def check():
    gray=np.array([[2,3,4],[7,8,9]],dtype=np.uint8)
    bgr=np.zeros((2,3,3),np.uint8)
    bgr[...,0]=91
    bgr[...,2]=13
    depth=np.array([[1,2,np.nan],[np.inf,0,-1]],np.float32)
    frame=dict(bgr=bgr,depth=depth)
    # Most recently inserted explicit image wins, even with a later container.
    picked=encode_frame_preview(dict(bgr=bgr,mask=gray,frame=frame))
    assert picked['source']=='mask' and picked['data']==gray.tobytes()
    color=encode_frame_preview(dict(frame=frame))
    assert color['source']=="frame['bgr']" and color['data'][:3]==bytes([13,0,91])
    standalone=encode_frame_preview(dict(depth=depth,probability=np.ones((2,2),np.float32)))
    assert standalone is None
    alias=encode_frame_preview(dict(frame=frame,depth_m=depth))
    assert alias['source']=='depth_m' and alias['range_m']==[1,2]
    assert list(alias['data'])==[255,48,0,0,0,0]
    d=encode_frame_preview(dict(frame={'depth':depth}))
    assert d['source']=="frame['depth']"
    nodata=encode_frame_preview(dict(frame={'depth':np.full((1,5),np.nan,np.float32)}))
    assert nodata['range_m'] is None and nodata['data']==bytes(5)
    # A very large logical image has a one-pixel backing store. An eager contiguous copy
    # of this entire input would exceed practical memory; only the sampled pixels belong on IPC.
    huge=np.broadcast_to(np.array([91,0,13],np.uint8), (100000,200000,3))
    thumb=encode_frame_preview(dict(camera=huge))
    assert (thumb['width'],thumb['height'])==(320,160)
    assert thumb['original_width']==200000 and len(thumb['data'])<=MAX_WIDTH*MAX_HEIGHT*3
    assert thumb['data']==bytes([13,0,91])*(320*160)
    striped=gray[::-1,::2]
    assert encode_frame_preview(dict(image=striped))['data']==striped.tobytes()
    assert encode_frame_preview(dict(x=Trap(),y=gray.view(TrapArray),z=np.zeros((1,1,4),np.uint8))) is None
    assert encode_frame_preview(dict(empty=gray[:0],object_array=np.empty((2,2),object))) is None

    app=QApplication.instance() or QApplication([])
    widget=DebugImageView()
    widget.resize(380,220)
    widget.show()
    widget.set_preview(color)
    app.processEvents()
    image=widget.canvas.original.toImage()
    assert image.pixelColor(0,0).getRgb()[:3]==(13,0,91)
    widget.set_preview(picked)
    assert widget.canvas.original.toImage().pixelColor(2,1).red()==9
    widget.set_preview(d)
    assert '1–2 m' in widget.caption.text()
    widget.set_preview(dict(color,data=b''))
    assert widget.canvas.original is None
    widget.set_preview(None)
    assert not widget.caption.text() and widget.canvas.pixmap().isNull()
    widget.close()
    print('OK: explicit and nested BGR/gray/depth, alias semantics, unusual inputs, strided and huge views, Qt pixels and clear.')


if __name__=='__main__':
    check()
