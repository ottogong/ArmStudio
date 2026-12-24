"""桌面实拍工作进程。按行输出 JSON，历史图只拟合一次，实时流逐帧清洗。"""
from contextlib import closing
from pathlib import Path
import argparse
import base64
import ipaddress
import json
from queue import Empty, SimpleQueue
import threading
import time

import cv2 as cv
import numpy as np

from ..pocket_vision import (CALIBRATION, Detector, Tracker, MARKERS,
                             TAG_MOTION_THRESHOLD_PX, TOP_HEIGHT_MM, align_corners)
from ..vision import read_image
from ..desk_frame import DEFAULT_EDGE, EDGES
from .hue_session import HueSession
from .tcp_input import TcpInput, iter_commands
from .clean_blocks import BlockCleaner
from .three_tags import ThreeTags

DEMO_IMAGE = CALIBRATION.parent / "images" / "desk.png"


class FrameRate:
    """按完成时刻统计实际吞吐量，首个完整计时窗口前不报数。"""
    def __init__(self):
        self.reset()

    def reset(self):
        self.start = self.last = self.fps = None
        self.count = 0

    def tick(self, now):
        if self.last is None or now <= self.last or now - self.last > 1.5:
            self.reset()
            self.start = self.last = now
            return None
        self.last = now
        self.count += 1
        if now - self.start >= 1.:
            self.fps = round(self.count / (now - self.start), 1)
            self.start, self.count = now, 0
        return self.fps


def cv_backend(detector):
    # 仅报告当前识别线程选择的预处理路径，不能从显卡存在与否推断算子执行位置。
    if detector.gpu and cv.ocl.useOpenCL():
        device = cv.ocl.Device_getDefault()
        if device.type() & cv.ocl.DEVICE_TYPE_GPU:
            return {"backend": "OpenCL", "gpu_name": device.name()}
    return {"backend": "CPU", "gpu_name": ""}


class DeskTracker(Tracker):
    """无末端反馈时全算。有反馈时保留近区、新增、移动优先，另轮询一块远区。"""
    def __init__(self):
        super().__init__(near_mm=75., far_budget=1)
        self.cleaner = BlockCleaner()

    def schedule(self, candidates, tcp):
        jobs = super().schedule(candidates, tcp)
        if tcp is None:
            return [(key, track, item, "ALL") for key, track, item, _ in jobs]
        return jobs


class DeskMarkers:
    """半分辨率漏码时，改用原图和另一种采样尺度。只采用真实解码的指定 ID。"""
    required = {tag for tag, _ in MARKERS}

    def __init__(self, original):
        self.original = original
        p = cv.aruco.DetectorParameters()
        p.perspectiveRemovePixelPerCell = 10
        # 读每个码元中央的 4×4 像素，降低边缘反光的影响。保持原有校验强度。
        p.perspectiveRemoveIgnoredMarginPerCell = .30
        self.extra = cv.aruco.ArucoDetector(
            cv.aruco.getPredefinedDictionary(cv.aruco.DICT_4X4_50), p)
        self.frame = None
        self.visible = {}

    def detectMarkers(self, gray):
        corners, ids, rejected = self.original.detectMarkers(gray)
        found = {} if ids is None else {int(k): c for k,c in zip(ids.ravel(), corners)}
        if not self.required.issubset(found):
            full = cv.cvtColor(self.frame, cv.COLOR_BGR2GRAY)
            for scale, threshold in ((.5,150), (.33,None), (1.,None), (.5,125), (.5,175)):
                if threshold:
                    other = cv.threshold(gray,threshold,255,cv.THRESH_BINARY)[1]
                else:
                    other = full if scale == 1. else cv.resize(full, None, fx=scale, fy=scale,
                                                              interpolation=cv.INTER_AREA)
                boxes, keys, _ = self.extra.detectMarkers(other)
                if keys is None:
                    continue
                for k, box in zip(keys.ravel(), boxes):
                    if int(k) in found or int(k) not in self.required:
                        continue
                    xy = ((box + .5)/scale - .5).astype(np.float32)
                    refined = cv.cornerSubPix(full, xy.copy(), (5,5), (-1,-1),
                                               (cv.TERM_CRITERIA_COUNT | cv.TERM_CRITERIA_EPS, 20,.02))
                    if np.max(np.linalg.norm(xy-refined, axis=2)) < 6:
                        xy = refined
                    # ArmStudio 以半分辨率坐标为输入，内部再乘 2 加 0.5。
                    found[int(k)] = (xy-.5)/2
                if self.required.issubset(found):
                    break
        self.visible = {k:v for k,v in found.items() if k in self.required}
        return list(found.values()), np.asarray(list(found),np.int32) if found else None, rejected


def read_usb(latest, done):
    try:
        from ..live_calibration import usb_devices
        from ..vision_source import Input
        indices = [index for index, _, pocket in usb_devices() if pocket]
        if len(indices) != 1:
            raise ConnectionError("需要唯一的 OsmoPocket3 USB 摄像头，请检查连接和网络摄像头模式")
        with closing(Input("usb", indices[0])) as source:
            last = time.monotonic()
            first = None
            capture = FrameRate()
            while not done:
                ok, frame = source.cap.read()
                now = time.monotonic()
                if not ok or frame is None or not frame.size:
                    if now-last > 3.:
                        raise TimeoutError("USB 连续 3 秒无画面，请检查线缆和机身模式")
                    time.sleep(.02)
                    continue
                last = now
                # DirectShow 刚切换到 1080p 时第一帧可能仍有 720p 的有效画幅。
                # 跳过切换期，防止把过渡帧算出的外参当成遮挡时的基准。
                if first is None:
                    first = now
                if now-first < .35:
                    continue
                latest[0] = (now, frame, capture.tick(now))
    except Exception as exc:
        done.append(f"USB 摄像头 · {exc}")


class UsbDetector(Detector):
    """对接触的同色方块，用已知的 50 mm 边长改善拟合初值。"""
    def reset_pose(self):
        super().reset_pose()
        self.three = ThreeTags()

    def update_pose(self, gray):
        before = self.reference_tags
        # 原 ArmStudio 检测器在缺码时保留外参，并检查可见码相对基准的位移。
        super().update_pose(gray)
        if not before and self.plane is None:
            self.three.observe(self)
        elif len(before) == 3 and self.plane is not None and len(self.reference_tags) == 3:
            # 三码估位没有完整基准，不能继续降级到两个或更少的码。
            if self.observed_tags.keys() != before.keys():
                self.reset_pose()
                self.pose_status = "三码估位中断，等待稳定桌码"
                clear_tracks(self.tracker)
                return
        if before and self.reference_tags is not before:
            if before.keys() != self.reference_tags.keys() or any(
                    np.linalg.norm(self.reference_tags[k] - old, axis=1).max() > TAG_MOTION_THRESHOLD_PX
                    for k, old in before.items()):
                clear_tracks(self.tracker)
            if self.plane is None:
                self.three.blocked = True
        if self.plane is None and self.three.blocked:
            self.pose_status = "机位变化，请露出四码或按 R 重新定位"

    def pose_label(self):
        if self.plane is None:
            return self.pose_status
        missing = sorted(self.markers.required.difference(self.markers.visible))
        if not missing:
            return "四码已定位"
        if len(self.reference_tags) == 3:
            return f"三码估位 · {missing[0]} 号角为推算"
        if not self.markers.visible:
            return "沿用上次定位 · 全部遮挡，无法判断移机"
        return "沿用上次定位 · 缺 " + "、".join(map(str, missing))

    def candidates(self, frame):
        items, gray, lab = super().candidates(frame)
        kept = []
        for item in items:
            x, y = item.center
            # 三色桌边界。剔除画面外物件和落在已解码桌码里的蓝色反光。
            if abs(x) > 280 or abs(y-150) > 215:
                continue
            rect = cv.boundingRect(item.contour)
            center = (rect[0]+rect[2]/2, rect[1]+rect[3]/2)
            if any(cv.pointPolygonTest(box, center, False) >= 0
                   for box in self.markers.visible.values()):
                continue
            if item.top_box is not None:
                # 分缝会侵蚀顶面边界。先扩回名义半对角线，再由原算法
                # 在原始像素搜索四条真实边，仍需通过尺寸和角度检查。
                points = self.plane.xy(item.top_box)
                origin = points.mean(axis=0)
                v = points - origin
                unit = v / np.linalg.norm(v, axis=1, keepdims=True)
                guess = origin + unit * (TOP_HEIGHT_MM / np.sqrt(2))
                # 小幅抖动时以前一次的四角辅助初值，不复用旧测量结果。
                for track in self.tracker.previous.values():
                    if track.color != item.color or track.corners_xy is None:
                        continue
                    if np.linalg.norm(track.corners_xy.mean(axis=0)-origin) < 2.5:
                        old = align_corners(guess, track.corners_xy)
                        if np.max(np.linalg.norm(old-guess,axis=1)) < 4.:
                            guess = .3*guess + .7*old
                        break
                item.top_box = self.plane.pixels(guess)
            kept.append(item)
        return kept, gray, lab


def send(**data):
    # 画面不写磁盘，标准输出只用于这两个本地进程之间的通信。
    print(json.dumps(data, separators=(",", ":"), allow_nan=False), flush=True)


def read_stream(url, latest, done):
    try:
        import av
    except ImportError:
        done.append("无线接收需要 PyAV，可改用 USB 摄像头或选择历史图片")
        return
    try:
        capture = FrameRate()
        options = {"listen": "1", "probesize": "65536", "analyzeduration": "300000"}
        with av.open(url, "r", format="flv", options=options, timeout=(300., 5.)) as source:
            for frame in source.decode(video=0):
                if done:
                    return
                if frame.width * frame.height > 4096 * 2160:
                    raise ValueError("视频分辨率太高，请改用 1080p")
                # 始终解码，视觉处理落后时跳过旧帧。
                now = time.monotonic()
                latest[0] = (now, frame, capture.tick(now))
        done.append("相机已停止推流")
    except Exception as exc:
        if latest[0] is not None:
            done.append("推流已断开，旧坐标已清空。请先重新开始接收，再推流。")
        else:
            done.append(f"未收到视频，请核对网络、端口及推流地址 · {exc}")


def clear_tracks(tracker):
    tracker.previous.clear()
    if isinstance(tracker, DeskTracker):
        tracker.cleaner.reset()


def reset_reference(detector, tracker):
    detector.reset_pose()
    clear_tracks(tracker)
    if isinstance(detector.markers, DeskMarkers):
        detector.markers.visible.clear()
        detector.markers.frame = None


def measure(detector, tracker, image, number, stamp, demo=False, full=False, tcp=None):
    height, width = image.shape[:2]
    report = dict(size=f"{width}×{height}", rows=[], candidates=0, stamp=stamp,
                  base_edge=detector.base_edge)
    overlay = image.copy()
    if (width, height) == (1920, 1080):
        # USB 的固定桌面保留本次会话的机位。无线和单帧演示仍须当帧四码齐全。
        previous_tags = detector.reference_tags
        if not isinstance(detector, UsbDetector):
            detector.reset_pose()
        if isinstance(detector.markers, DeskMarkers):
            detector.markers.frame = image
        cleaning = isinstance(tracker, DeskTracker) and not demo
        rows = tracker.process(image, overlay, detector, tcp, number, stamp, include_raw=cleaning)
        if not isinstance(detector, UsbDetector) and previous_tags and detector.reference_tags:
            if any(np.linalg.norm(detector.reference_tags[k] - v, axis=1).max() > TAG_MOTION_THRESHOLD_PX
                   for k, v in previous_tags.items()):
                clear_tracks(tracker)
                rows = []
        report.update(cv_backend(detector))
        report["dynamic"] = tcp is not None
        report["near"] = sum(o["schedule"] == "NEAR" for o in rows)
        report["attempts"] = sum(o["schedule"] != "WAIT" for o in rows)
        if isinstance(detector.markers, DeskMarkers):
            tags = detector.markers.visible
            report["tags"] = sorted(tags)
        report["candidates"] = len(rows)
        report["measured"] = sum(o["fresh"] for o in rows)
        if detector.plane is None:
            clear_tracks(tracker)
        elif cleaning:
            report["rows"] = tracker.cleaner.update(rows, stamp, tcp)
        else:
            report["rows"] = [o for o in rows if o["fresh"] and (demo or o["stable"]) and
                              np.isfinite([o["x_mm"], o["y_mm"], o["theta_deg"]]).all()]
        report["pose"] = "四码已定位" if detector.plane is not None else detector.pose_status
        if isinstance(detector, UsbDetector):
            report["pose"] = detector.pose_label()
            report["estimated"] = len(detector.reference_tags) == 3
            if detector.plane is not None:
                report["height_mm"] = float(detector.plane.camera[2])
    else:
        reset_reference(detector, tracker)
        report["pose"] = "仅预览，请切换为横屏 1080p"
    return dict(report, jpg=encode_preview(overlay, full or demo))


def encode_preview(overlay, full=False):
    height, width = overlay.shape[:2]
    # 只切换同帧标注图的传输尺寸，相机、识别分辨率和机位基准保持不变。
    limit = (1920, 1080) if full else (960, 600)
    ratio = min(1., limit[0]/width, limit[1]/height)
    preview = cv.resize(overlay, None, fx=ratio, fy=ratio, interpolation=cv.INTER_AREA) if ratio < 1 else overlay
    ok, jpg = cv.imencode(".jpg", preview, [cv.IMWRITE_JPEG_QUALITY, 92 if full else 88])
    if not ok:
        raise RuntimeError("画面编码失败")
    return base64.b64encode(jpg).decode("ascii")


def main(argv=None):
    parser = argparse.ArgumentParser()
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--address", type=ipaddress.IPv4Address)
    modes.add_argument("--usb", action="store_true")
    modes.add_argument("--video", type=Path, help="离线录像，按标称帧率处理")
    modes.add_argument("--demo", action="store_true", help="单帧回放，默认使用随附的桌面实拍图")
    parser.add_argument("--image", type=Path, help="指定单帧实拍图，建议横屏 1920×1080")
    parser.add_argument("--port", type=int, default=1935)
    parser.add_argument("--calibration", type=Path, default=CALIBRATION)
    parser.add_argument("--base-edge", choices=EDGES, default=DEFAULT_EDGE)
    parser.add_argument("--hue-profile", type=Path)
    args = parser.parse_args(argv)
    demo = args.address is None and not args.usb
    if args.image is not None and (not demo or args.video):
        raise ValueError("历史图片不能与实时采集同时启用")
    cls = UsbDetector if args.usb or demo else Detector
    detector = cls(pose_interval=1, calibration_file=args.calibration, base_edge=args.base_edge)
    tracker = DeskTracker()
    if isinstance(detector, UsbDetector):
        detector.markers = DeskMarkers(detector.markers)
        detector.tracker = tracker
    hues = HueSession(detector, tracker, args.hue_profile) if args.usb or demo else None
    if args.video:
        from .offline import analyze, video_frames
        with closing(video_frames(args.video)) as frames:
            for report in analyze(frames, detector, tracker):
                # 录像的相对时间用于清洗，进程通信使用本机单调时钟。
                report["stamp"] = time.monotonic()
                send(**report, color_hint=hues.warning)
        return
    if demo:
        # 历史图只展示一次拟合结果，不将重复图片冒充三帧稳定观测。
        path = args.image or DEMO_IMAGE
        if args.image is None and not path.is_file():
            raise FileNotFoundError("没有随附的历史实拍图，请选择本地桌面图片")
        report = measure(detector, tracker, read_image(path), 1, time.monotonic(), demo=True)
        send(**report, color_hint=hues.warning)
        return
    latest, done = [None], []
    reset, full = threading.Event(), threading.Event()
    tcp = TcpInput()
    logic = FrameRate()
    actions = SimpleQueue()

    def commands():
        try:
            for line in iter_commands(0):
                if line == b"Q":
                    break
                if line == b"R" and args.usb:
                    tcp.feed(b"@tcp off")
                    reset.set()
                elif line == b"L":
                    full.set()
                elif line == b"S":
                    full.clear()
                elif args.usb and line in (b"H", b"T", b"U", b"C", b"P"):
                    tcp.feed(b"@tcp off")
                    actions.put(line.decode("ascii"))
                else:
                    tcp.feed(line)
        except OSError:
            pass
        finally:
            tcp.feed(b"@tcp off")
            # 主程序退出或关闭写端后及时放开摄像头。
            done.append(None)

    threading.Thread(target=commands, daemon=True).start()
    if args.usb:
        thread = threading.Thread(target=read_usb, args=(latest, done), daemon=True)
    else:
        if not any(args.address in ipaddress.IPv4Network(net) for net in
                   ("192.168.0.0/16","10.0.0.0/8","172.16.0.0/12","127.0.0.0/8")):
            raise ValueError("请选用家庭局域网的 IPv4 地址")
        url = f"rtmp://{args.address}:{args.port}/live/pocket3"
        thread = threading.Thread(target=read_stream, args=(url, latest, done), daemon=True)
    thread.start()
    prev, number = 0., 0
    while not done:
        item = latest[0]
        if item is None or item[0] == prev:
            time.sleep(.01)
            continue
        stamp, frame, fps = item
        if reset.is_set() or stamp - prev > 1.5:
            reset.clear()
            logic.reset()
            reset_reference(detector, tracker)
            if hues and hues.guide:
                hues.guide.interrupt()
        prev = stamp
        number += 1
        bgr = frame if args.usb else frame.to_ndarray(format="bgr24")
        if hues:
            while True:
                try:
                    action = actions.get_nowait()
                except Empty:
                    break
                hues.command(action)
                tracker.cleaner.reset()
        if hues and hues.guide:
            logic.reset()
            preview, data = hues.sample(bgr, stamp)
            send(stamp=stamp, hue=data, jpg=encode_preview(preview))
        else:
            report = measure(detector, tracker, bgr, number, stamp, full=full.is_set(),
                             tcp=tcp.current())
            if hues:
                report["color_hint"] = hues.hint(bgr, [r for r in report["rows"] if r["fresh"]], stamp)
            if "backend" not in report:
                logic.reset()
            # 每个不同源帧完成整轮测量后才计一次。预览、标定及历史单帧不计数。
            cv_fps = logic.tick(time.monotonic()) if "backend" in report else None
            send(**report, fps=fps, cv_fps=cv_fps)
        time.sleep(.005)
    thread.join(2.)
    if done[0]:
        send(error=done[0])


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        send(error=str(exc))
        raise
