"""Regenerate bundled thumbnails from the actual initial MuJoCo models."""
import json
from pathlib import Path
import sys

import cv2
import numpy as np

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from studio.control import Session

VIEWS={
    "bench":(293,-38,.31,[.08,.011,.036]),
    "r2":(320,-33,.79,[.11,.06,.09]),
    "slides":(228,-49,.36,[0,0,.033]),
    "v1":(295,-26,.46,[-.115,0,.056]),
    "v2_j1_j2":(343,-40,.57,[.128,-.018,.095]),
    "vision_target":(268,-58,.33,[.087,.038,.016]),
    "pose_stage":(138,-24,.40,[.017,.005,.097]),
}


def render(ids=()):
    catalog=ROOT/"assets/examples/catalog.json"
    for entry in json.loads(catalog.read_text(encoding="utf-8-sig"))["examples"]:
        if ids and entry["id"] not in ids:
            continue
        with Session.load(ROOT/entry["project"]) as session:
            if entry["id"]=="vision":
                frame=session.capture("overhead")["bgr"]
                # Contain the entire real camera frame, including all four desk tags.
                h,w=frame.shape[:2]
                size=min(700/w,390/h)
                image=cv2.resize(frame,(round(w*size),round(h*size)),interpolation=cv2.INTER_AREA)
                bgr=np.full((390,700,3),41,np.uint8)
                y,x=(390-image.shape[0])//2,(700-image.shape[1])//2
                bgr[y:y+image.shape[0],x:x+image.shape[1]]=image
            else:
                az,el,d,center=VIEWS[entry["id"]]
                bgr=session.engine.render(700,390,az,el,d,center,axes=False,trail=False)[:,:,::-1]
            ok,compressed=cv2.imencode(".jpg",bgr,[cv2.IMWRITE_JPEG_QUALITY,87])
            if not ok:raise RuntimeError("JPEG 编码失败")
            path=catalog.parent/entry["preview"]
            path.write_bytes(compressed.tobytes())
            print(entry["id"],path.stat().st_size)


if __name__=="__main__":
    render(sys.argv[1:])
