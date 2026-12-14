"""普通棋盘格的逐帧引导采集。输入原始 BGR，时间用单调时钟秒，不接管相机或文件。"""
from dataclasses import dataclass
from pathlib import Path
from time import monotonic

import cv2 as cv
import numpy as np

from .calibration import Board, View, coverage, fit


# 坐标供预览绘制下一张的建议中心。不同镜头的视场和桌面范围不同，允许用户就近取景。
_POSES = (
    ((.50, .50), "棋盘放在画面中央，平放，露出完整边框"),
    ((.50, .50), "在中央，把棋盘左边抬向镜头约 20°"),
    ((.50, .50), "换一边，把右边抬向镜头约 20°"),
    ((.50, .50), "仍在中央，把上边抬向镜头约 20°"),
    ((.50, .50), "换一边，把下边抬向镜头约 20°"),
    ((.25, .50), "移到画面左侧，稍抬起右边"),
    ((.75, .50), "移到画面右侧，稍抬起左边"),
    ((.50, .26), "移到画面上方，稍抬起下边"),
    ((.50, .74), "移到画面下方，稍抬起上边"),
    ((.25, .26), "移到左上角，斜放，四边都要入镜"),
    ((.75, .26), "移到右上角，稍抬起左下角"),
    ((.75, .74), "移到右下角，稍抬起左上角"),
    ((.25, .74), "移到左下角，稍抬起右上角"),
    ((.50, .50), "回到中央，整块棋盘向镜头靠近一点"),
    ((.50, .50), "在中央转动约 30°，再稍抬起一条边"),
    ((.30, .50), "移到左侧，长边竖着放，稍向镜头倾斜"),
    ((.70, .50), "移到右侧，长边仍竖着放，换个倾斜方向"),
    ((.50, .50), "回到中央，斜着抬高右上角，保持棋盘平整"),
)


@dataclass(frozen=True)
class CaptureStatus:
    message: str
    instruction: str
    corners: np.ndarray
    progress: float
    captured: bool
    count: int
    done: bool


class GuidedCalibration:
    def __init__(self, board=Board(), target=18):
        board.validate()
        if board.kind != "chessboard":
            raise ValueError("自动采集需要普通棋盘格")
        if not 3 <= target <= len(_POSES):
            raise ValueError("请选择 3 到 18 张标定图")
        self.board, self.target = board, target
        self.pattern = (board.cols, board.rows)
        self._grid = np.zeros((board.rows * board.cols, 3), np.float32)
        self._grid[:, :2] = np.mgrid[:board.cols, :board.rows].T.reshape(-1, 2) * board.square_mm
        self.reset()

    @property
    def count(self):
        return len(self.views)

    @property
    def done(self):
        return self.count >= self.target

    @property
    def instruction(self):
        return "采集完成，可以放下棋盘" if self.done else _POSES[self.count][1]

    @property
    def target_xy(self):
        return None if self.done else _POSES[self.count][0]

    def interrupt(self):
        """暂停、丢板和流中断都需要重新累计稳定时间。"""
        self._anchor = None
        self._last = None
        self._samples = 0

    def reset(self):
        self.frames = []
        self.views = []
        self.interrupt()

    def undo(self):
        if self.views:
            self.views.pop()
            self.frames.pop()
        self.interrupt()

    def _distance(self, a, b):
        # OpenCV 可能把同一块板从另一端开始编号。方形阵列还可能旋转 90°。
        grid = a.reshape(self.board.rows, self.board.cols, 2)
        turns = range(4) if self.board.rows == self.board.cols else (0, 2)
        return min(np.linalg.norm(np.rot90(grid, k).reshape(-1, 2) - b)
                   for k in turns) / np.sqrt(len(a))

    def _tilt(self, uv, size):
        # 图像到板面的单应矩阵分母随图像坐标的变化，近似反映透视倾斜。
        # 坐标按画幅归一化，逆序编号或板面内旋转不会改变分母。
        xy = (uv - np.array(size) / 2) / max(size)
        H = cv.findHomography(xy, self._grid[:, :2], 0)[0]
        return H[2, :2] / H[2, 2] if H is not None and abs(H[2, 2]) > 1e-8 else np.zeros(2)

    def _detect(self, gray):
        ok, points = cv.findChessboardCornersSB(gray, self.pattern, cv.CALIB_CB_NORMALIZE_IMAGE)
        return points.reshape(-1, 2) if ok else np.empty((0, 2), np.float32)

    def _quality(self, gray, uv):
        h, w = gray.shape
        if coverage(uv, (w, h)) < 1.2:
            return "棋盘太小，请把它向镜头靠近一些"
        if np.any(uv < 5) or np.any(uv > (w - 6, h - 6)):
            return "棋盘太靠边，请往画面内移一点"
        # 只在棋盘的横、纵黑白边缘测清晰度，避免桌面纹理掩盖失焦。
        edges = [cv.estimateChessboardSharpness(gray, self.pattern, uv.reshape(-1, 1, 2),
                                               vertical=v)[0] for v in (False, True)]
        if any(not np.isfinite(e).all() or e[2] - e[1] < 30 for e in edges):
            return "棋盘对比度低，请补光或避开反光"
        # 边缘的过渡宽度以原图像素为单位。1080p USB 实拍每格约 54 px，
        # 即使角点稳定，过渡带也可能有 6 px。随格距调节，避免大棋盘被误拒。
        grid = uv.reshape(self.board.rows, self.board.cols, 2)
        pitch = min(np.median(np.linalg.norm(np.diff(grid, axis=a), axis=2)) for a in (0, 1))
        blur_limit = max(3.5, min(.16 * pitch, max(w, h) / 235))
        if max(e[0] for e in edges) > blur_limit:
            return "棋盘模糊，请稳住并等镜头对焦"
        return ""

    def process(self, bgr, now=None):
        """每张新帧调用一次。仅在刚收下这一帧时 captured 为真。"""
        now = monotonic() if now is None else now
        uv = np.empty((0, 2), np.float32)

        def status(message, progress=0., captured=False):
            return CaptureStatus(message, self.instruction, uv, progress, captured, self.count, self.done)

        def reject(message):
            self.interrupt()
            return status(message)

        if self.done:
            return status("已完成全部采集", 1.)
        size = bgr.shape[1::-1]
        if self.views and size != self.views[0].size:
            return reject("分辨率已改变，请恢复原分辨率或重新开始")
        gray = cv.cvtColor(bgr, cv.COLOR_BGR2GRAY)
        scale = min(1., 640 / max(size))
        preview = cv.resize(gray, None, fx=scale, fy=scale, interpolation=cv.INTER_AREA) if scale < 1 else gray
        uv = self._detect(preview)
        if not len(uv):
            return reject(f"请让整块 {self.board.cols}×{self.board.rows} 内角点棋盘入镜，手别挡住格子")
        uv = (uv + .5) * (np.float32(size) / np.float32(preview.shape[1::-1])) - .5
        quality = self._quality(gray, uv)
        if quality:
            return reject(quality)
        for view in self.views:
            # 原地抬起一边时，角点位移可能依然很小，但透视会明显变化。
            if (self._distance(uv, view.uv) < .008 * max(size)
                    and np.linalg.norm(self._tilt(uv, size) - self._tilt(view.uv, size)) < .20):
                return reject("这个姿势已采过，可以换位置或换个倾角")

        # 与稳定段的第一帧比较，防止缓慢移动时帧间位移很小而误拍。
        tolerance = max(2.5, .0028 * max(size))
        if (self._anchor is None or not 0 < now - self._last <= .65
                or self._distance(uv, self._anchor) > tolerance):
            self._anchor, self._start, self._samples = uv.copy(), now, 0
        self._last = now
        self._samples += 1
        progress = min(1., (now - self._start) / .65, self._samples / 4)
        if progress < 1:
            return status("棋盘已找到，保持不动", progress)

        # 预览只负责跟踪。收下前在同一张原图上重新做亚像素检测，与图片求内参一致。
        if scale < 1:
            uv = self._detect(gray)
            if not len(uv) or self._distance(uv, self._anchor) > tolerance:
                return reject("请稳住棋盘，让整块棋盘清晰入镜")
            quality = self._quality(gray, uv)
            if quality:
                return reject(quality)
        name = f"pose_{self.count + 1:02}.png"
        self.frames.append(bgr.copy())
        self.views.append(View(Path(name), name, size, self._grid, uv.copy(), ""))
        self.interrupt()
        message = "采集完成，可以放下棋盘" if self.done else f"第 {self.count} 张已采好，可以换位置"
        return status(message, 1., True)

    def fit(self, mode=""):
        roles = ["holdout" if self.count >= 7 and i % 5 == 2 else "fit" for i in range(self.count)]
        tilts = [self._tilt(v.uv, v.size) for v, role in zip(self.views, roles) if role == "fit"]
        # 一整组平移图即使重投影误差很小也无法可靠估计焦距。
        if len(tilts) >= 3 and np.linalg.norm(np.std(tilts, axis=0)) < .035:
            raise ValueError("这组棋盘的倾角几乎相同，请重拍几张，分别抬高左边、右边和上边")
        return fit(self.views, roles, self.board, mode)
