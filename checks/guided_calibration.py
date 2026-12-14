"""无相机、无界面的逐帧标定回归测试。可选回放工作区已有的 Pocket 3 原图。"""
import json
from pathlib import Path
import sys
from time import perf_counter

import cv2 as cv
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio.calibration import Board, calibration_arrays
from studio.guided_calibration import GuidedCalibration
from studio.vision import read_image


K = np.float64([[1180., 0., 962.4], [0., 1186., 541.7], [0., 0., 1.]])
REAL = ROOT.parent / "Pocket3/images/calibration_1796465028312"


def render(i, dx=0, tilt=0):
    """按独立给定的内参与姿态投影 10×7 格棋盘。"""
    squares = (np.indices((7, 10)).sum(axis=0) % 2 * 210 + 18).astype(np.uint8)
    texture = cv.resize(squares, (1000, 700), interpolation=cv.INTER_NEAREST)
    corners = np.float32([[0, 0], [1000, 0], [1000, 700], [0, 700]]) - .5
    xyz = np.float64([[-125, -87.5, 0], [125, -87.5, 0], [125, 87.5, 0], [-125, 87.5, 0]])
    depth = 555. + 31 * (i % 4)
    cx = (960, 486, 1430, 830, 1130)[i % 5] + dx
    cy = (540, 705, 360, 450, 645, 610)[i % 6]
    t = np.float64([(cx-K[0, 2])/K[0, 0]*depth, (cy-K[1, 2])/K[1, 1]*depth, depth])
    angles = np.deg2rad([(0, 14, -24, -10)[i % 4], (0, -20, 12, 23, 6)[i % 5],
                         (0, 6, 14, -9, 28, 89)[i % 6]])
    angles[0] += np.deg2rad(tilt)
    target = cv.projectPoints(xyz, angles, t, K, None)[0].reshape(4, 2).astype(np.float32)
    gray = cv.warpPerspective(texture, cv.getPerspectiveTransform(corners, target),
                              (1920, 1080), borderValue=244)
    return cv.cvtColor(cv.GaussianBlur(gray, (5, 5), .8), cv.COLOR_GRAY2BGR)


def transitions():
    g = GuidedCalibration()
    base = render(0)
    blank = np.full_like(base, 180)
    blurred = cv.GaussianBlur(base, (31, 31), 5.)
    # 在约 53 px 的方格上模拟 USB 实拍观察到的约 6 px 过渡带。
    softened = cv.GaussianBlur(base, (17, 17), 2.3)
    test = GuidedCalibration()
    for j in range(5):
        measured = test.process(softened, j * .2)
    assert measured.captured
    for frame in (blank, blurred):
        for j in range(5):
            state = g.process(frame, j * .2)
            assert not state.captured and not state.progress, state.message
    assert len(state.corners) == 54 and "模糊" in state.message
    # 慢移每帧都很小，但累计位移超限。
    for j in range(10):
        assert not g.process(render(0, 3 * j), 2 + j * .18).captured
    g.interrupt()
    for j in range(4):
        state = g.process(base, 5 + j * .18)
    assert 0 < state.progress < 1
    assert not g.process(blank, 5.72).progress
    assert not g.process(base, 5.9).progress
    assert not g.process(base, 6.9).progress  # 断流
    assert not g.process(base, 6.9).progress  # 重复时间戳
    g.interrupt()
    # 小幅手抖允许通过，最后一帧有效期独立于相机缓冲区。
    for j, dx in enumerate((0, -2, 1, 2, 0)):
        frame = render(0, dx)
        state = g.process(frame, 7 + j * .18)
    assert state.captured and state.count == 1 and "可以换位置" in state.message
    frame.fill(0)
    assert np.array_equal(g.frames[0], base)
    assert g._distance(state.corners, state.corners[::-1]) == 0
    square = GuidedCalibration(Board(cols=6, rows=6))
    uv = state.corners.reshape(6, 9, 2)[:, :6]
    assert square._distance(uv.reshape(-1, 2), np.rot90(uv).reshape(-1, 2)) == 0
    for j in range(8):
        state = g.process(base, 8 + j * .18)
        assert not state.captured and state.count == 1 and not state.progress
    assert "分辨率" in g.process(base[::2, ::2], 10).message
    assert g.count == 1
    tilted = render(0, tilt=20)
    for j in range(5):
        state = g.process(tilted, 11 + j * .18)
    assert state.captured and state.count == 2  # 原地抬起边沿也算换角度
    g.undo()
    g.undo()
    assert not g.frames and not g.views and g.target_xy == (.5, .5)
    for i in range(3):
        flat = render(0, dx=i * 80)
        for j in range(5):
            state = g.process(flat, 13 + 2 * i + j * .18)
        assert state.captured
    try:
        g.fit()
    except ValueError as exc:
        assert "倾角" in str(exc)
    else:
        raise AssertionError("只平移的平放棋盘无法可靠估计焦距")


def replay(images):
    g = GuidedCalibration()
    times = []
    for i, frame in enumerate(images):
        assert all(0 < v < 1 for v in g.target_xy)
        guides = g.instruction
        for j in range(5):
            start = perf_counter()
            state = g.process(frame, 2 * i + j * .18)
            times.append((perf_counter() - start) * 1000)
            assert state.captured == (j == 4), (i, j, state.message)
        assert state.count == i + 1 and state.instruction != guides
        assert state.corners.shape == (54, 2) and state.corners.dtype == np.float32
        assert g.views[-1].name == f"pose_{i + 1:02}.png"
        assert np.array_equal(g.frames[-1], frame)
        if i == 2:
            # 隔了多个视角再回到旧姿态，仍然不连拍。
            for j in range(5):
                assert not g.process(g.frames[0], 5 + j * .18).captured
    assert g.done and g.target_xy is None and not g.process(frame, 37).captured
    g.undo()
    assert not g.done and len(g.frames) == g.count == 17
    for j in range(5):
        state = g.process(frame, 38 + j * .18)
    assert state.done and state.captured
    result = json.loads(json.dumps(g.fit("逐帧回放"), allow_nan=False))
    assert len(result["used_images"]) == 14
    assert result["holdout_images"] == [f"pose_{i:02}.png" for i in (3, 8, 13, 18)]
    assert result["rms_px"] < .35 and result["holdout_rms_px"] < .35
    g.reset()
    assert not g.done and not g.frames and not g.views
    preview = np.array(times).reshape(-1, 5)
    print(result["image_size"], "RMS / holdout (px)", result["rms_px"], result["holdout_rms_px"],
          "median preview / capture (ms)", round(np.median(preview[:, :4]), 1), round(np.median(preview[:, 4]), 1))
    return result


if __name__ == "__main__":
    transitions()
    result = replay(render(i) for i in range(18))
    estimated, _ = calibration_arrays(result)
    assert result["image_size"] == [1920, 1080]
    assert np.allclose(estimated.diagonal()[:2], K.diagonal()[:2], rtol=.015)
    assert np.linalg.norm(estimated[:2, 2] - K[:2, 2]) < 5
    if REAL.is_dir():
        replay(read_image(REAL / f"pose_{i:02}.png") for i in range(1, 19))
    print("guided calibration OK")
