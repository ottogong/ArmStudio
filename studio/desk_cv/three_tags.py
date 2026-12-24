"""USB 首次仅见三码时，三个内角求位姿，另外九个角验证，再用十二个角精化。"""
import cv2 as cv
import numpy as np

from ..pocket_vision import DESK, MARKERS, TOP_HEIGHT_MM, TopPlane


# 按 7、8、9、10 的顺序，沿各自黑框从工作区内角开始绕行。名义边长 40 mm。
_OFFSETS = np.float64([
    [(0, 0), (-1, 0), (-1, 1), (0, 1)],
    [(0, 0), (0, -1), (-1, -1), (-1, 0)],
    [(0, 0), (1, 0), (1, -1), (0, -1)],
    [(0, 0), (0, 1), (1, 1), (1, 0)],
])
_BOXES = np.repeat(DESK[:, None, :], 4, axis=1)
_BOXES[:, :, :2] += 40. * _OFFSETS


def _valid(plane, xyz, corners, *, independent):
    if not np.isfinite(plane.camera).all() or plane.camera[2] <= TOP_HEIGHT_MM:
        return False
    if np.any((DESK @ plane.axes.T + plane.translation.reshape(3))[:, 2] <= 0):
        return False
    projected = plane.pixels(xyz[:, :2], 0.).reshape(3, 4, 2)
    delta = np.linalg.norm(corners - projected, axis=2)
    if independent:
        delta = delta[:, 1:]
    # 1080p 实拍中桌码黑框约 86 像素。容许打印与粘贴偏差，拒绝多解或码的方向错误。
    return np.max(delta) <= 16. and np.mean(delta**2) <= 9.**2


def estimate(tags, matrix, distortion):
    """只接受一个通过校验的解。缺码的投影只供绘图，不能当作实测。"""
    ids = [i for i, (k, _) in enumerate(MARKERS) if k in tags]
    if len(ids) != 3:
        return None
    corners = np.float64([np.roll(tags[k], -j, axis=0) for k, j in MARKERS if k in tags])*2 + .5
    if not np.isfinite(corners).all():
        return None
    observed = corners[:, 0].copy()
    xyz = _BOXES[ids].reshape(-1, 3)
    try:
        _, rotations, translations = cv.solveP3P(DESK[ids], observed, matrix, distortion,
                                                  flags=cv.SOLVEPNP_AP3P)
        candidates = [TopPlane(matrix, distortion, r, t) for r, t in zip(rotations, translations)]
        valid = [p for p in candidates if _valid(p, xyz, corners, independent=True)]
        if len(valid) != 1:
            return None
        first = valid[0]
        ok, rot, trans = cv.solvePnP(xyz, corners.reshape(-1, 2), matrix, distortion,
                                     first.rotation.copy(), first.translation.copy(), True)
    except cv.error:
        return None
    if not ok:
        return None
    plane = TopPlane(matrix, distortion, rot, trans)
    if not _valid(plane, xyz, corners, independent=False):
        return None
    pixels = plane.pixels(DESK[:, :2], 0.)
    if not np.isfinite(pixels).all() or np.any(pixels < 0) or np.any(pixels >= [1920, 1080]):
        return None
    pixels[ids] = observed
    return plane, pixels


class ThreeTags:
    """连接或主动重定位后，连续六帧稳定的同三张桌码才允许首次估位。"""
    def __init__(self):
        self.frames = []
        self.blocked = False

    def observe(self, detector):
        tags = detector.observed_tags
        if self.blocked or len(tags) != 3:
            self.frames.clear()
            return
        if self.frames:
            first = self.frames[0]
            if first.keys() != tags.keys() or any(
                    np.linalg.norm(tags[k]-first[k], axis=1).max() > 1.5 for k in tags):
                self.frames.clear()
        self.frames.append(tags)
        if len(self.frames) < 6:
            return
        reference = {k: np.median([frame[k] for frame in self.frames], axis=0) for k in tags}
        self.frames.clear()
        result = estimate(reference, detector.matrix, detector.distortion)
        if result is None:
            detector.pose_status = "三码几何校验未通过，请露出四码"
            return
        plane, detector.pose_pixels = result
        detector.set_plane(plane)
        detector.reference_tags = reference
        detector.tag_boxes = [cv.boundingRect(box) for box in reference.values()]
