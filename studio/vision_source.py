"""视觉实验室的文件、设备和算法进程。每次请求处理一帧，支持暂停和跳转。"""
from pathlib import Path
import json
import runpy
import sys
from time import monotonic
import traceback

import cv2 as cv
import numpy as np

from .vision import Replay, bgr_image, colored_tops, deproject, draw_tops, read_image, save_image


class Input:
    def __init__(self, kind, source):
        self.kind = kind
        self.cap = self.replay = self.image = None
        self.index = 0
        self.started = monotonic()
        self.count, self.fps = None, 15.
        if kind == "image":
            self.image = read_image(source)
            self.count = 1
        elif kind == "dataset":
            self.replay = Replay(source)
            self.count = len(self.replay.rows)
            self.fps = self.replay.rows[0]["fps"]
        elif kind in {"video","usb"}:
            self.cap = (cv.VideoCapture(int(source), cv.CAP_DSHOW) if kind == "usb"
                        else cv.VideoCapture(str(source)))
            if not self.cap.isOpened():
                self.close()
                raise OSError(f"无法打开视频源 {source}")
            if kind == "usb":
                self.cap.set(cv.CAP_PROP_FRAME_WIDTH, 1920)
                self.cap.set(cv.CAP_PROP_FRAME_HEIGHT, 1080)
            else:
                self.count = int(self.cap.get(cv.CAP_PROP_FRAME_COUNT)) or None
            fps = self.cap.get(cv.CAP_PROP_FPS)
            if 0 < fps <= 240:
                self.fps = fps
        else:
            raise ValueError(f"未知输入类型 {kind}")

    def read(self, index=None):
        if index is None:
            index = self.index
        if index < 0 or (self.count is not None and index >= self.count):
            return None
        if self.kind == "dataset":
            frame = self.replay.read(index)
        else:
            if self.image is not None:
                image = self.image
            else:
                if index != self.index:
                    if self.kind == "usb" or not self.cap.set(cv.CAP_PROP_POS_FRAMES,index):
                        raise ValueError("此输入不支持定位")
                ok, image = self.cap.read()
                if not ok:
                    if self.kind == "usb":
                        raise OSError("USB 视频流未返回图像，请重连或检查设备占用")
                    return None
            stamp = monotonic()-self.started if self.kind == "usb" else index/self.fps
            frame = {"bgr":image,"time":stamp,"depth":None}
        self.index = index + 1
        return frame

    def close(self):
        if self.replay is not None:
            self.replay.close()
        if self.cap is not None:
            self.cap.release()


class Processor:
    def __init__(self, name, script=None, calibration_file=None):
        self.name = name
        if name == "pocket":
            from .pocket_vision import CALIBRATION, Detector, Tracker
            self.detector = Detector(calibration_file=calibration_file or CALIBRATION)
            self.tracker = Tracker(75.,1)
            self.intrinsics = None
        elif name == "undistort":
            if not calibration_file:
                raise ValueError("请先导入实拍标定，或从图片求内参并保存到工程")
            self.calibration = json.loads(Path(calibration_file).read_text(encoding="utf-8-sig"))
            self.maps = None
            self.map_size = None
        elif name == "markers":
            self.detector = cv.aruco.ArucoDetector(cv.aruco.getPredefinedDictionary(cv.aruco.DICT_4X4_50))
        elif name == "custom":
            path = Path(script).resolve(strict=True)
            if str(path.parent) not in sys.path:
                sys.path.insert(0,str(path.parent))
            self.func = runpy.run_path(str(path)).get("process_frame")
            if not callable(self.func):
                raise ValueError("处理器需定义 process_frame(bgr, info)，返回 (BGR图像, 结果字典)")
        elif name not in {"raw","tops"}:
            raise ValueError(f"未知算法 {name}")

    def apply(self, frame, index):
        image = frame["bgr"]
        if self.name == "raw":
            return image, {}
        if self.name == "undistort":
            from .calibration import calibration_arrays
            size = image.shape[1::-1]
            if frame.get("K") is not None:
                raise ValueError("本处理器使用实拍标定，请打开镜头照片、视频或 USB 输入")
            if self.map_size != size:
                K,D = calibration_arrays(self.calibration,size)
                self.maps = cv.initUndistortRectifyMap(K,D,None,K,size,cv.CV_32FC1)
                self.map_size = size
            return cv.remap(image,*self.maps,cv.INTER_LINEAR), dict(image_size=size,
                    mode=self.calibration.get("mode","未记录镜头模式"),calibration_size=self.calibration["image_size"])
        if self.name == "markers":
            corners, ids, _ = self.detector.detectMarkers(image)
            overlay = image.copy()
            if ids is not None:
                cv.aruco.drawDetectedMarkers(overlay,corners,ids)
            return overlay, {"ids":[] if ids is None else ids.ravel().tolist(),
                            "corners_px":[box.reshape(-1,2).tolist() for box in corners]}
        if self.name == "pocket":
            if frame.get("K") is not None:
                # Original detector's edge lengths and area thresholds are in 1080p pixels.
                # Letterbox the image and transform K using OpenCV pixel-center geometry.
                h,w = image.shape[:2]
                ratio = min(1920/w, 1080/h)
                dw,dh = round(w*ratio),round(h*ratio)
                left,top = (1920-dw)//2,(1080-dh)//2
                padded = np.zeros((1080,1920,3),np.uint8)
                padded[top:top+dh,left:left+dw] = cv.resize(image,(dw,dh))
                transform = np.array([[dw/w,0,left+(dw/w-1)/2],
                                      [0,dh/h,top+(dh/h-1)/2],[0,0,1]])
                K = transform @ np.asarray(frame["K"])
                if self.intrinsics is None or not np.array_equal(K,self.intrinsics):
                    self.detector.set_pinhole(K)
                    self.intrinsics = K.copy()
                image = padded
            elif image.shape[1::-1] != (1920,1080):
                raise ValueError("此 Pocket3 测量使用 1920×1080 实拍与对应标定，请切换输入或算法")
            overlay = image.copy()
            rows = self.tracker.process(image,overlay,self.detector,None,index+1,frame["time"])
            if frame.get("K") is not None:
                overlay = cv.resize(overlay[top:top+dh,left:left+dw], (w,h), interpolation=cv.INTER_AREA)
            return overlay, {"pose":self.detector.pose_status,"objects":rows}
        if self.name == "tops":
            tops = colored_tops(frame)
            return draw_tops(frame,tops), {"objects":[{k:v for k,v in r.items() if k != "outline_px"} for r in tops]}
        info = {k:v for k,v in frame.items() if k != "bgr"}
        overlay, result = self.func(image.copy(), info)
        if not isinstance(result, dict):
            raise ValueError("process_frame 的第二个返回值必须为可写入 JSON 的字典")
        return bgr_image(overlay), result


def source_worker(pipe, kind, source, algorithm, custom, calibration_file=None):
    reader = None
    try:
        reader = Input(kind, source)
        processor = Processor(algorithm, custom, calibration_file)
        pipe.send(("ready", reader.count, reader.fps))
        while True:
            command, value = pipe.recv()
            if command == "close":
                break
            if command == "read":
                if value is not None and value != reader.index:
                    processor = Processor(algorithm, custom, calibration_file)
                incoming = reader.read(value)
                if incoming is None:
                    pipe.send(("end",))
                    continue
                frame = incoming
                index = reader.index - 1
                overlay, report = processor.apply(frame, index)
                report = dict(index=index,time=frame["time"],source=kind,
                              sensors=frame.get("sensors",{}), result=report)
                report_text = json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2)
                height,width = overlay.shape[:2]
                ratio = min(1., 960/width, 640/height)
                preview = cv.resize(overlay,(round(width*ratio),round(height*ratio)),
                                    interpolation=cv.INTER_AREA) if ratio < 1 else overlay
                pipe.send(("frame",index,preview,report_text))
            elif command == "save":
                save_image(value, overlay)
                pipe.send(("saved", str(value)))
            elif command == "freeze_plane":
                raw=frame["bgr"]
                K=frame.get("K")
                lens=None if K is None else dict(camera_matrix=np.asarray(K).tolist(),dist_coeffs=[0.]*5,
                                                 image_size=list(raw.shape[1::-1]))
                pipe.send(("plane_frame",raw,frame.get("name",""),lens))
            elif command == "probe":
                image = frame["bgr"]
                if overlay.shape[:2] != image.shape[:2]:
                    raise ValueError("处理器改变了图像尺寸，无法在叠图中定位原始像素")
                h,w = image.shape[:2]
                x,y = min(w-1,int(value[0]*w)),min(h-1,int(value[1]*h))
                prefix = ""
                if processor.name == "undistort":
                    prefix = f"去畸变坐标 ({x}, {y}) · 原图"
                    x,y = (round(float(m[y,x])) for m in processor.maps)
                    if not 0 <= x < w or not 0 <= y < h:
                        pipe.send(("probe","此去畸变位置超出原图视场"))
                        continue
                bgr = image[y,x]
                hsv = cv.cvtColor(bgr.reshape(1,1,3),cv.COLOR_BGR2HSV)[0,0]
                details = prefix+f"像素 ({x}, {y})  ·  BGR {tuple(map(int,bgr))}  ·  HSV {tuple(map(int,hsv))}"
                depth = frame.get("depth")
                if depth is not None and np.isfinite(depth[y,x]):
                    xyz = deproject(frame,[[x,y]],depth[y,x])[0] * 1000
                    details += "  ·  世界 XYZ (%.1f, %.1f, %.1f) mm" % tuple(xyz)
                pipe.send(("probe",details))
            else:
                raise ValueError(f"未知视觉工作命令 {command}")
    except (EOFError,BrokenPipeError):
        pass
    except Exception:
        try:
            pipe.send(("error",traceback.format_exc()))
        except (OSError,EOFError):
            pass
    finally:
        if reader is not None:
            reader.close()
        pipe.close()
