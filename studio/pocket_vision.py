"""Pocket3/cube_live.py 的标记定位、方块顶面拟合与追踪。保留原算法与毫米坐标。
由工作区 1080p 桌面预览的纯视觉部分迁入，采集、GUI 和设备控制由调用方负责。
"""
from collections import deque
from dataclasses import dataclass, field
import json
from pathlib import Path

import cv2 as cv
import numpy as np

from .desk_frame import DEFAULT_EDGE, DEPTH_MM, EDGES, OPPOSITE_EDGE

CALIBRATION = Path(__file__).resolve().parents[1] / "assets/pocket3/intrinsics.json"
IMAGE_SIZE = (1920, 1080)


def load_calibration(path):
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    matrix = np.asarray(data["camera_matrix"], dtype=np.float64)
    distortion = np.asarray(data["dist_coeffs"], dtype=np.float64).ravel()
    size = np.asarray(data["image_size"], dtype=float)
    if (size.shape != (2,) or not np.isfinite(size).all() or min(size) <= 0
            or not np.isclose(size[0]/size[1], IMAGE_SIZE[0]/IMAGE_SIZE[1], rtol=.001)
            or matrix.shape != (3,3) or not np.isfinite(matrix).all()
            or min(matrix[0,0],matrix[1,1]) <= 0 or not np.allclose(matrix[2],[0,0,1])
            or len(distortion) not in (4,5,8,12,14) or not np.isfinite(distortion).all()):
        raise ValueError("标定需要 16:9 图像尺寸、有效 3×3 针孔内参和 OpenCV 畸变系数")
    scale = IMAGE_SIZE[0] / size[0]
    matrix[:2] *= scale
    matrix[:2,2] += (scale-1)/2
    return matrix, distortion
TOP_HEIGHT_MM = 50.0
DEFAULT_HUES = {"R": ((0, 9), (158, 179)), "G": ((51, 98),), "B": ((99, 137),)}
DEFAULT_POSE_INTERVAL = 5  # 按处理过的识别帧计数，1 表示逐帧复核桌码。
TAG_MOTION_THRESHOLD_PX = 3.0  # 半分辨率画面中，桌码角点相对上次有效定位的位移。
MARKERS = ((7, 0), (8, 3), (9, 1), (10, 0))
DESK = np.float64([[-200, 300, 0], [-200, 0, 0], [200, 0, 0], [200, 300, 0]])
RING_ANGLES = np.linspace(0, 2*np.pi, 72, endpoint=False)
UNIT_CIRCLE = np.column_stack((np.cos(RING_ANGLES), np.sin(RING_ANGLES)))


class TopPlane:
    """将像素射线与方块顶面 Z=50 mm 相交。"""

    def __init__(self, matrix, distortion, rotation, translation):
        self.matrix, self.distortion = matrix, distortion
        self.rotation, self.translation = rotation, translation
        self.axes = cv.Rodrigues(rotation)[0]
        self.camera = (-self.axes.T @ translation).ravel()

    def xy(self, pixels):
        norm = cv.undistortPoints(np.float64(pixels).reshape(-1, 1, 2),
                                  self.matrix, self.distortion).reshape(-1, 2)
        rays = np.column_stack((norm, np.ones(len(norm)))) @ self.axes
        return self.camera[:2] + rays[:, :2] * ((TOP_HEIGHT_MM - self.camera[2]) / rays[:, 2:3])

    def pixels(self, xy, height_mm=TOP_HEIGHT_MM):
        xyz = np.column_stack((xy, np.full(len(xy), height_mm)))
        pixels, _ = cv.projectPoints(xyz, self.rotation, self.translation,
                                     self.matrix, self.distortion)
        return pixels.reshape(-1, 2)


def rectangle_axes(angle):
    c, s = np.cos(angle), np.sin(angle)
    return np.array([[c, s], [-s, c]])


def rectangle(low, high, axes):
    return np.array([[low[0], low[1]], [high[0], low[1]],
                     [high[0], high[1]], [low[0], high[1]]]) @ axes


def dominant_axes(segments, contour, plane):
    directions, weights = [], []
    for segment in segments:
        length = np.linalg.norm(segment[1] - segment[0])
        if length < 25 or cv.pointPolygonTest(contour, tuple(segment.mean(0)), True) < -3:
            continue
        dx, dy = np.diff(plane.xy(segment), axis=0)[0]
        directions.append(np.arctan2(dy, dx))
        weights.append(length)
    if not weights:
        return None
    angles, weights = np.array(directions), np.array(weights)
    # 正方形的四条边以 90° 为周期，同一个方向组一起投票。
    diff = np.degrees(np.angle(np.exp(4j * (angles[:, None] - angles))) / 4)
    best = np.argmax(np.exp(-(diff / 3.5) ** 2) @ weights)
    keep = np.abs(diff[best]) < 5
    return rectangle_axes(np.angle(np.sum(weights[keep] * np.exp(4j * angles[keep]))) / 4)


def fit_edge(a, b, center, lab, origin):
    edge = b - a
    length = np.linalg.norm(edge)
    if length < 10:
        return None
    normal = np.array([-edge[1], edge[0]]) / length
    if (a - center) @ normal < 0:
        normal = -normal
    offsets = np.arange(-8, 8, .5, dtype=np.float32)
    # 只用中间的直边，避开圆角。
    base = a + np.linspace(.19, .81, 33)[:, None] * edge
    sample = base[:, None, :] + offsets[None, :, None] * normal - origin
    profile = cv.remap(lab, np.float32(sample[:, :, 0]), np.float32(sample[:, :, 1]),
                       cv.INTER_LINEAR, borderMode=cv.BORDER_REPLICATE)
    change = np.linalg.norm(profile[:, 2:] - profile[:, :-2], axis=2)
    score = np.median(change, axis=0)
    peaks = 1 + np.flatnonzero((score[1:-1] > score[:-2]) & (score[1:-1] >= score[2:]))
    peaks = peaks[score[peaks] > max(2, .18 * score.max())]
    strongest = peaks[0] if len(peaks) else np.argmax(score)
    positions = offsets[1:-1]
    nearby = np.flatnonzero(abs(positions - positions[strongest]) <= 2.5)
    chosen = positions[nearby[np.argmax(change[:, nearby], axis=1)]]
    points = base + chosen[:, None] * normal
    vx, vy, x, y = cv.fitLine(np.float32(points), cv.DIST_HUBER, 0, .001, .001).ravel()
    return [-vy, vx, vy * x - vx * y]


@dataclass
class Face:
    color: str
    corners: np.ndarray
    center: np.ndarray
    angle: float


@dataclass
class Candidate:
    color: str
    center: np.ndarray
    contour: np.ndarray
    top_box: np.ndarray | None = None  # 仅接缝分割出的顶面已有独立四边初值


def split_tops(contour, mask, lab, plane):
    """在合并的同色区域内沿亮度边缘分割，只接收有近方形实测轮廓的顶面。"""
    x, y, w, h = cv.boundingRect(contour)
    x0, y0 = max(0, x-2), max(0, y-2)
    roi = np.s_[y0:y+h+2, x0:x+w+2]
    origin = np.int32([x0, y0])
    inside = np.zeros(mask[roi].shape, np.uint8)
    cv.drawContours(inside, [contour-origin], -1, 255, cv.FILLED)
    edges = cv.Canny(lab[roi][:, :, 0], 12, 32)
    interior = inside & mask[roi] & ~cv.dilate(edges, np.ones((3, 3), np.uint8))
    pieces, _ = cv.findContours(interior, cv.RETR_EXTERNAL, cv.CHAIN_APPROX_SIMPLE)
    for piece in pieces:
        if cv.contourArea(piece) < 850:
            continue
        piece = piece + origin
        xy = plane.xy(2 * piece + .5).astype(np.float32)
        rect = cv.minAreaRect(xy)
        width, height = rect[1]
        if (35 <= min(width, height) and max(width, height) <= 54
                and cv.contourArea(xy) >= .72 * width * height):
            yield piece, rect[0], plane.pixels(cv.boxPoints(rect))


def measure_face(frame, gray_small, lab_small, contour, color, plane, line_detector):
    # 颜色和初始四边在半分辨率找，最后的边缘拟合仍从 1080p 画面采样。
    x, y, w, h = cv.boundingRect(contour)
    height, width = gray_small.shape
    if min(x, y, width-x-w, height-y-h) <= 0:
        return None
    x0, y0 = np.maximum([x-9, y-9], 0)
    x1, y1 = min(width, x+w+9), min(height, y+h+9)
    origin = np.array([2*x0, 2*y0])
    segments = line_detector.detect(gray_small[y0:y1, x0:x1])[0]
    contour = contour * 2
    axes = None
    if segments is not None:
        axes = dominant_axes(segments.reshape(-1, 2, 2) * 2 + origin + .5, contour, plane)
    crop = frame[2*y0:2*y1, 2*x0:2*x1]
    if axes is None:
        segments = line_detector.detect(cv.cvtColor(crop, cv.COLOR_BGR2GRAY))[0]
        if segments is not None:
            axes = dominant_axes(segments.reshape(-1, 2, 2) + origin, contour, plane)
    if axes is None:
        return None
    projected = plane.xy(contour) @ axes.T
    low, high = projected.min(0), projected.max(0)
    camera_xy = plane.camera[:2] @ axes.T
    scale = (plane.camera[2] - TOP_HEIGHT_MM) / plane.camera[2]
    low = np.where(low > camera_xy, camera_xy + (low-camera_xy)/scale, low)
    high = np.where(high < camera_xy, camera_xy + (high-camera_xy)/scale, high)
    center = plane.pixels(rectangle(low, high, axes)).mean(0)
    cx, cy = np.rint((center-origin-.5)/2).astype(int)
    lab = lab_small[y0:y1, x0:x1].astype(np.float32)
    if not (7 <= cx < lab.shape[1]-7 and 7 <= cy < lab.shape[0]-7):
        return None
    patch = lab[cy-7:cy+8, cx-7:cx+8]
    reference = np.median(patch, axis=(0, 1))
    radius = max(5, np.percentile(np.linalg.norm(patch-reference, axis=2), 98) + 3)
    mask = (np.linalg.norm(lab-reference, axis=2) < radius).astype(np.uint8)
    mask = cv.morphologyEx(mask, cv.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    _, labels = cv.connectedComponents(mask)
    votes = np.bincount(labels[cy-3:cy+4, cx-3:cx+4].ravel())[1:]
    if not votes.size:
        return None
    rows, cols = np.where(labels == votes.argmax()+1)
    if len(rows) < 25:
        return None
    top = plane.xy(np.column_stack((cols, rows)) * 2 + origin + .5) @ axes.T
    low, high = np.percentile(top, [.8, 99.2], axis=0)
    box = plane.pixels(rectangle(low, high, axes))
    return refine_box(crop, origin, box, color, plane)


def refine_box(crop, origin, box, color, plane):
    smooth = cv.GaussianBlur(cv.cvtColor(crop, cv.COLOR_BGR2LAB), (5, 5), 1).astype(np.float32)
    lines = [fit_edge(a, b, box.mean(0), smooth, origin)
             for a, b in zip(box, np.roll(box, -1, axis=0))]
    if any(line is None for line in lines):
        return None
    intersections = np.cross(np.roll(lines, 1, axis=0), lines)
    if np.min(abs(intersections[:, 2])) < .1:
        return None
    corners = intersections[:, :2] / intersections[:, 2:]
    if np.max(np.linalg.norm(corners - box, axis=1)) > 35:
        return None
    xy = plane.xy(corners)
    edges = np.roll(xy, -1, axis=0) - xy
    lengths = np.linalg.norm(edges, axis=1)
    if not np.all((42 <= lengths) & (lengths <= 58)):
        return None
    directions = edges / lengths[:, None]
    if np.max(abs(np.sum(directions * np.roll(directions, 1, axis=0), axis=1))) > .22:
        return None
    angle = np.degrees(np.angle(np.exp(4j*np.arctan2(edges[:, 1], edges[:, 0])).mean()))/4 % 90
    return Face(color, corners, xy.mean(0), angle)


class Detector:
    def __init__(self, pose_interval=DEFAULT_POSE_INTERVAL, calibration_file=CALIBRATION,
                 *, base_edge=DEFAULT_EDGE):
        if base_edge not in EDGES:
            raise ValueError("未知的底座桌码边")
        self.base_edge = base_edge
        if pose_interval < 1:
            raise ValueError("桌码复核间隔至少为 1 帧")
        self.pose_interval = pose_interval
        cv.ocl.setUseOpenCL(True)
        self.gpu = cv.ocl.useOpenCL() and bool(cv.ocl.Device_getDefault().type() & cv.ocl.DEVICE_TYPE_GPU)
        self.matrix, self.distortion = load_calibration(calibration_file)
        self.hue_limits = DEFAULT_HUES
        params = cv.aruco.DetectorParameters()
        params.cornerRefinementMethod = cv.aruco.CORNER_REFINE_SUBPIX
        self.markers = cv.aruco.ArucoDetector(cv.aruco.getPredefinedDictionary(cv.aruco.DICT_4X4_50), params)
        self.lines = cv.createLineSegmentDetector()
        self.reset_pose()

    def set_hue_profile(self, profile):
        """只切换 HSV 色相范围。默认沿用原始阈值，内外参均不变。"""
        if profile is None:
            self.hue_limits = DEFAULT_HUES
        else:
            from .hue_calibration import hue_ranges
            self.hue_limits = hue_ranges(profile)

    def color_masks(self, hsv):
        masks = []
        for color in ("R", "G", "B"):
            parts = [cv.inRange(hsv, (int(low), 93, 33), (int(high), 255, 255))
                     for low, high in self.hue_limits[color]]
            masks.append((color, parts[0] if len(parts) == 1 else cv.bitwise_or(*parts)))
        return masks

    def set_pinhole(self, matrix):
        """模拟镜头的内参已在调用方换算到算法使用的 1920×1080 像素系。"""
        self.matrix = np.array(matrix, dtype=np.float64, copy=True)
        self.distortion = np.zeros(5, dtype=np.float64)
        self.reset_pose()

    def reset_pose(self):
        self.plane = None
        self.reference_tags = {}
        self.observed_tags = {}
        self.pose_pixels = None
        self.tag_boxes = []
        self.frames_until_check = 0
        self.pose_status = "等待四张桌码定位"

    def set_plane(self, plane):
        """三码、四码都先在原始标记系验算。只在接收新解时换系，沿用机位不重复旋转。"""
        if self.base_edge == OPPOSITE_EDGE:
            # 桌码点 = diag(-1,-1,1) @ 工程点 + (0,300,0)，先换系再投影。
            axes = plane.axes @ np.diag([-1., -1., 1.])
            rotation = cv.Rodrigues(axes)[0]
            translation = plane.translation.reshape(3, 1) + DEPTH_MM * plane.axes[:, 1:2]
            plane = TopPlane(plane.matrix, plane.distortion, rotation, translation)
        self.plane = plane

    def update_pose(self, gray):
        if self.frames_until_check:
            self.frames_until_check -= 1
            return
        self.frames_until_check = self.pose_interval - 1
        corners, ids, _ = self.markers.detectMarkers(gray)
        tags = {} if ids is None else dict(zip(ids.ravel(), (c[0] for c in corners)))
        self.observed_tags = {k: tags[k] for k, _ in MARKERS if k in tags}
        missing = [str(k) for k, _ in MARKERS if k not in tags]
        if missing:
            # 与上次四码齐全时的基准比，避免缓慢移动被误当作静止。
            moved = any(np.max(np.linalg.norm(tags[k] - old, axis=1)) > TAG_MOTION_THRESHOLD_PX
                        for k, old in self.reference_tags.items() if k in tags)
            if moved:
                self.reset_pose()
            if self.plane is None:
                self.pose_status = "等待定位，缺少桌码 " + "、".join(missing)
            else:
                self.pose_status = "沿用上次定位，复核时缺少桌码 " + "、".join(missing)
            return
        pixels = np.float64([tags[k][j] for k, j in MARKERS])*2 + .5
        ok, rot, trans = cv.solvePnP(DESK, pixels, self.matrix, self.distortion)
        plane = TopPlane(self.matrix, self.distortion, rot, trans) if ok else None
        if plane is None or not np.isfinite(plane.camera).all() or plane.camera[2] <= TOP_HEIGHT_MM:
            self.reset_pose()
            self.pose_status = "等待有效机位"
            return
        self.set_plane(plane)
        # 与 solvePnP 共用同一组原图内角。ArUco 的第 0 角不一定是工作区内角。
        self.pose_pixels = pixels
        self.reference_tags = {k: tags[k] for k, _ in MARKERS}
        self.tag_boxes = [cv.boundingRect(tag) for tag in self.reference_tags.values()]
        self.pose_status = f"基准已定位，每 {self.pose_interval} 个识别帧复核"

    def candidates(self, frame):
        # 将整帧只上传一次，在 OpenCL 设备上缩图、转换颜色、做颜色掩膜。
        source = cv.UMat(frame) if self.gpu else frame
        small = cv.resize(source, None, fx=.5, fy=.5, interpolation=cv.INTER_AREA)
        gray = cv.cvtColor(small, cv.COLOR_BGR2GRAY)
        hsv = cv.cvtColor(small, cv.COLOR_BGR2HSV)
        lab = cv.cvtColor(small, cv.COLOR_BGR2LAB)
        masks = self.color_masks(hsv)
        if self.gpu:
            gray, lab = gray.get(), lab.get()
        self.update_pose(gray)
        if self.plane is None:
            return [], gray, lab
        candidates = []
        for color, mask in masks:
            if self.gpu:
                mask = mask.get()
            # 同色背景可能在图像外沿形成一圈。保留孔洞内不相连的前景块，
            # 只对前景边界进行拟合，不把背景环内侧当作另一块方块。
            contours, hierarchy = cv.findContours(mask, cv.RETR_CCOMP, cv.CHAIN_APPROX_SIMPLE)
            for index, contour in enumerate(contours):
                if hierarchy[0, index, 3] != -1:
                    continue
                if cv.contourArea(contour) <= 1750:
                    continue
                x, y, w, h = cv.boundingRect(contour)
                if x == 0 and y == 0 and (h, w) == mask.shape[:2]:
                    continue
                if any(tx-1 <= x and ty-1 <= y and x+w <= tx+tw+1 and y+h <= ty+th+1
                       for tx, ty, tw, th in self.tag_boxes):
                    continue
                hull = self.plane.xy(2 * cv.convexHull(contour)).astype(np.float32)
                if max(cv.minAreaRect(hull)[1]) > 82 or cv.contourArea(hull) > 4300:
                    for piece, center, box in split_tops(contour, mask, lab, self.plane):
                        candidates.append(Candidate(color, np.asarray(center), piece, box))
                else:
                    center = self.plane.xy([[2*x+w, 2*y+h]])[0]
                    candidates.append(Candidate(color, center, contour))
        return candidates, gray, lab


def align_corners(reference, corners):
    candidates = [np.roll(corners, shift, axis=0) for shift in range(4)]
    return min(candidates, key=lambda c: np.sum((c-reference)**2))


def draw_desk(frame, detector, candidates=()):
    """只写预览图。三码估位时缺失角单独标问号，坐标轴投影到桌面 Z=0。"""
    ink = (46, 38, 23)
    mint, amber = (178, 255, 42), (52, 196, 255)
    aa = cv.LINE_AA
    h, w = frame.shape[:2]

    def pixel(p):
        return tuple(np.rint(p).astype(np.int32))

    def label(text, center, color, scale=1.):
        font = cv.FONT_HERSHEY_DUPLEX
        (tw, th), _ = cv.getTextSize(text, font, scale, 2)
        x = int(np.clip(center[0] - tw/2, 14, w-tw-14))
        y = int(np.clip(center[1] + th/2, th+12, h-12))
        # 深色底衬使浅色尺带、白纸和深色桌垫上的字都能读清。
        cv.rectangle(frame, (x-10, y-th-8), (x+tw+10, y+8), ink, -1, aa)
        cv.putText(frame, text, (x, y), font, scale, color, 2, aa)

    points = detector.pose_pixels
    # 尚未建立基准时，只标出已解码的框，不虚构缺失的工作区。
    if points is None:
        for key, tag in detector.observed_tags.items():
            box = tag * 2 + .5
            cv.polylines(frame, [np.rint(box).astype(np.int32)], True, (232, 232, 232), 3, aa)
            label(str(key), box.mean(0), (255, 255, 255))
        return

    held = len(detector.observed_tags) < len(MARKERS)
    color = amber if held else mint
    center = points.mean(0)
    if held:
        segments = []
        for a, b in zip(points, np.roll(points, -1, axis=0)):
            length = max(1., np.linalg.norm(b-a))
            start = np.arange(0., length, 32.)
            ends = np.stack((start, np.minimum(start+19., length)), axis=1)
            segments.extend(a + ends[:, :, None] * ((b-a)/length))
        paths = np.rint(segments).astype(np.int32)
    else:
        paths = [np.rint(points).astype(np.int32)]
    cv.polylines(frame, paths, not held, ink, 6, aa)
    cv.polylines(frame, paths, not held, color, 3, aa)

    # 标签沿工作区外侧排布，尺寸以桌面坐标为准，随视角一起转动。
    # 400 mm 标签始终放在远离底座的长边，让出坐标原点。
    far = (1, 2) if detector.base_edge == OPPOSITE_EDGE else (0, 3)
    for i, j in (far, (0, 1)):
        mid = (points[i]+points[j])/2
        outward = (mid-center)/max(1., np.linalg.norm(mid-center))
        span = np.linalg.norm(DESK[i]-DESK[j])
        label(f"{span:.0f} mm", mid + outward * (40 + 57*abs(outward[0])), color)
    # 桌码数组始终按 7、8、9、10 排列，用相邻两点确定标签方向。
    for (i, horizontal, vertical), (key, _) in zip(((0,3,1), (1,2,0), (2,1,3), (3,0,2)), MARKERS):
        p = points[i]
        across = points[horizontal] - p
        outward = p - points[vertical]
        pos = p + 59 * across/max(1., np.linalg.norm(across)) + 39 * outward/max(1., np.linalg.norm(outward))
        triple = len(detector.reference_tags) == 3
        inferred = triple and key not in detector.reference_tags
        label(f"{key}?" if inferred else str(key), pos, color, 1.12)
        if inferred:
            cv.drawMarker(frame, pixel(p), ink, cv.MARKER_TILTED_CROSS, 28, 8, aa)
            cv.drawMarker(frame, pixel(p), color, cv.MARKER_TILTED_CROSS, 28, 4, aa)
        elif held and not triple:
            cv.circle(frame, pixel(p), 13, ink, 8, aa)
            cv.circle(frame, pixel(p), 13, color, 4, aa)
        else:
            cv.circle(frame, pixel(p), 16, ink, -1, aa)
            cv.circle(frame, pixel(p), 12, color, -1, aa)
            cv.circle(frame, pixel(p), 5, ink, -1, aa)
            cv.circle(frame, pixel(p), 2, (255,255,255), -1, aa)

    origin, x, y = detector.plane.pixels([[0, 0], [50, 0], [0, 50]], height_mm=0.)
    for tip, text, tint in ((x, "+X", (106, 129, 255)), (y, "+Y", (255, 220, 81))):
        for stroke, thickness in ((ink, 10), (tint, 5)):
            cv.arrowedLine(frame, pixel(origin), pixel(tip), stroke, thickness, aa, tipLength=.22)
        label(text, tip + (tip-origin)*.49, tint)
    cv.circle(frame, pixel(origin), 12, ink, -1, aa)
    cv.circle(frame, pixel(origin), 8, (255, 255, 255), -1, aa)
    # 方块经过原点时给方块的坐标让位，白色原点和两条轴始终保留。
    if not any(abs(c.center[0]) < 52 and abs(c.center[1]+22) < 32 for c in candidates):
        label("(0, 0)", origin + (origin-y)*.44, (255, 255, 255), .93)


def draw_block(frame, plane, xy, top_color, name):
    corners = plane.pixels(xy)
    center_xy = xy.mean(axis=0)
    floor_pixels = plane.pixels(np.vstack((xy, center_xy)), height_mm=0)
    bottom = floor_pixels[:4]
    bottom_center = tuple(np.rint(floor_pixels[4]).astype(int))
    top = np.rint(corners).astype(np.int32)
    foot_color = (250, 220, 45)
    for upper, lower in zip(top, np.rint(bottom).astype(np.int32)):
        cv.line(frame, tuple(upper), tuple(lower), (240, 200, 145), 2, cv.LINE_AA)
    # 底面在实物下面，用虚线显示投影出的接触轮廓。
    for a, b in zip(bottom, np.roll(bottom, -1, axis=0)):
        length = np.linalg.norm(b - a)
        if length < 1:
            continue
        along = (b-a) / length
        starts = np.arange(0, length, 12.)
        ends = np.minimum(starts + 7., length)
        segments = a + np.stack((starts, ends), axis=1)[:, :, None] * along
        cv.polylines(frame, np.rint(segments).astype(np.int32), False, foot_color, 2, cv.LINE_AA)
    cv.polylines(frame, [top], True, top_color, 3, cv.LINE_AA)
    cv.drawMarker(frame, bottom_center, (20, 20, 20), cv.MARKER_CROSS, 16, 4, cv.LINE_AA)
    cv.drawMarker(frame, bottom_center, foot_color, cv.MARKER_CROSS, 16, 2, cv.LINE_AA)
    x, y = bottom_center
    for text, pos in ((name, (x-45, y-13)),
                      (f"({center_xy[0]:.0f}, {center_xy[1]:.0f}) mm", (x-50, y+25))):
        cv.putText(frame, text, pos, cv.FONT_HERSHEY_SIMPLEX, .55, (15, 15, 15), 3, cv.LINE_AA)
        cv.putText(frame, text, pos, cv.FONT_HERSHEY_SIMPLEX, .55, (255, 255, 255), 1, cv.LINE_AA)


@dataclass
class Track:
    color: str
    coarse_xy: np.ndarray
    last_attempt: int = -1
    attempted_xy: np.ndarray | None = None
    history: deque = field(default_factory=lambda: deque(maxlen=3))
    corners_xy: np.ndarray | None = None
    measured_at: float | None = None
    measured_frame: int | None = None

    def record(self, face, plane, stamp, number):
        if face is None:
            self.history.clear()
            self.corners_xy = self.measured_at = self.measured_frame = None
            return
        corners = plane.xy(face.corners)
        if self.history:
            corners = align_corners(self.history[-1], corners)
            delta = plane.pixels(corners) - plane.pixels(self.history[-1])
            if np.max(np.linalg.norm(delta, axis=1)) > 8:
                self.history.clear()
        self.history.append(corners)
        self.corners_xy = np.median(np.stack(self.history), axis=0) if len(self.history) == 3 else corners
        self.measured_at, self.measured_frame = stamp, number


class Tracker:
    def __init__(self, near_mm, far_budget):
        self.near_mm, self.far_budget = near_mm, far_budget
        self.previous = {}
        self.next_id = 1

    def schedule(self, candidates, tcp):
        pairs = sorted((np.linalg.norm(candidate.center - track.coarse_xy), i, key)
                       for i, candidate in enumerate(candidates)
                       for key, track in self.previous.items() if track.color == candidate.color)
        matched, used = {}, set()
        for distance, i, key in pairs:
            if distance < 35 and i not in matched and key not in used:
                matched[i] = key
                used.add(key)
        current, jobs, far = {}, [], []
        for i, candidate in enumerate(candidates):
            center = candidate.center
            key = matched.get(i)
            if key is None:
                key = self.next_id
                self.next_id += 1
                track = Track(candidate.color, center)
            else:
                track = self.previous[key]
            track.coarse_xy = center
            current[key] = track
            if tcp is not None and np.linalg.norm(center - tcp) <= self.near_mm:
                label = "NEAR"
            elif track.attempted_xy is None:
                label = "NEW"
            elif np.linalg.norm(center - track.attempted_xy) > 5:
                label = "MOVED"
            else:
                label = "WAIT"
                far.append((track.last_attempt, key))
            jobs.append((key, track, candidate, label))
        self.previous = current
        due = {key for _, key in sorted(far)[:self.far_budget]}
        return [(key, track, contour, "ROUND" if key in due else label)
                for key, track, contour, label in jobs]

    def process(self, raw, annotated, detector, tcp, number, stamp, mouse_pixel=None, *, include_raw=False):
        candidates, gray, lab = detector.candidates(raw)
        draw_desk(annotated, detector, candidates)
        if mouse_pixel is not None and detector.plane is not None:
            # 和顶面粗定位在同一高度取 XY，鼠标移到方块顶面即可指中它。
            tcp = detector.plane.xy([mouse_pixel])[0]
            ring = detector.plane.pixels(tcp + self.near_mm * UNIT_CIRCLE)
            color = (230, 85, 235)
            cv.polylines(annotated, [np.rint(ring).astype(np.int32)], True, color, 3, cv.LINE_AA)
            cv.drawMarker(annotated, tuple(np.rint(mouse_pixel).astype(int)), color,
                          cv.MARKER_CROSS, 24, 3, cv.LINE_AA)
        objects = []
        for key, track, candidate, label in self.schedule(candidates, tcp):
            contour = candidate.contour
            if label != "WAIT":
                track.last_attempt, track.attempted_xy = number, track.coarse_xy.copy()
                if candidate.top_box is None:
                    face = measure_face(raw, gray, lab, contour, track.color, detector.plane, detector.lines)
                else:
                    box = candidate.top_box
                    x, y, w, h = cv.boundingRect(np.float32(box))
                    x0, y0 = max(0, x-14), max(0, y-14)
                    crop = raw[y0:y+h+14, x0:x+w+14]
                    face = refine_box(crop, np.array([x0, y0]), box, track.color, detector.plane)
                track.record(face, detector.plane, stamp, number)
            xy = track.corners_xy
            name = f"{track.color}{key} {label}"
            row = dict(id=key, color=track.color, schedule=label, stable=len(track.history) == 3,
                       measured_at_s=track.measured_at, measured_frame=track.measured_frame,
                       fresh=xy is not None and track.measured_frame == number)
            if include_raw and label != "WAIT" and row["fresh"]:
                # 只交付本帧拟合，避免把重叠的三帧中位数当成新的独立采样。
                row["raw_xytheta"] = [float(face.center[0]), float(face.center[1]), float(face.angle)]
            if xy is None:
                x, y, w, h = cv.boundingRect(contour)
                cv.rectangle(annotated, (2*x, 2*y), (2*(x+w), 2*(y+h)), (150, 150, 150), 1)
                cv.putText(annotated, name + " ?", (2*x, 2*y-6), cv.FONT_HERSHEY_SIMPLEX,
                           .65, (200, 200, 200), 2, cv.LINE_AA)
            else:
                edges = np.roll(xy, -1, axis=0) - xy
                theta = np.degrees(np.angle(np.mean(np.exp(4j*np.arctan2(edges[:, 1], edges[:, 0]))))) / 4 % 90
                center = xy.mean(0)
                row.update(x_mm=float(center[0]), y_mm=float(center[1]), theta_deg=float(theta))
                color = {"WAIT": (170, 170, 170), "ROUND": (255, 165, 50)}.get(label, (20, 180, 255))
                draw_block(annotated, detector.plane, xy, color, f"{name} {theta:.0f}deg")
            objects.append(row)
        return objects
