"""离线回放方块顶面颜色，检查三色采集、退回、色相环和检测器的二值掩膜。"""
from copy import deepcopy
import json
from pathlib import Path
import sys

import cv2 as cv
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio.hue_calibration import HueCalibration, hue_ranges, validate_profile
from studio.pocket_vision import Detector
from studio.vision import read_image


# Pocket 3 USB 取色记录中的 18 帧中位 RGB。将色片放在检测尺寸的中心，周围为灰色桌面。
SWATCHES = ([141, 30, 45], [36, 162, 138], [52, 172, 216])


def frame(rgb):
    image = np.full((1080, 1920, 3), 175, np.uint8)
    image[480:600, 900:1020] = rgb[::-1]
    return image


def hue(h, s=205, v=170):
    pixel = cv.cvtColor(np.uint8([[[h, s, v]]]), cv.COLOR_HSV2RGB)[0, 0]
    return frame(pixel)


def hold(guide, image, start):
    for i in range(5):
        state = guide.process(image, start + .2 * i)
        assert not state["captured"] or i == 4
        assert 0. <= state["progress"] <= 1.
        json.dumps(state, allow_nan=False)
    return state


def test_capture():
    g = HueCalibration()
    assert g.box((1920, 1080)) == (932, 512, 988, 568)
    # 中心框四周的颜色不得进入采样。原图缩放 2×2 后的结果应与检测器相同。
    image = frame([40, 100, 200])
    image[512:568, 932:988] = [32, 24, 114]
    image[512:568:2, 932:988] = [58, 36, 168]
    state = g.process(image, 0.)
    assert state["rgb"] == SWATCHES[0] and state["h"] == 176
    g.interrupt()
    for i, rgb in enumerate(SWATCHES):
        state = hold(g, frame(rgb), 4 * i + 1)
        assert state["captured"] and len(state["samples"]) == i + 1
        assert state["h"] == (176, 84, 98)[i] and state["rgb"] == rgb
        assert (state["profile"] is None) == (i < 2)
        again = hold(g, frame(rgb), 4 * i + 2)
        assert not again["captured"] and again["samples"] == state["samples"]
    saved = json.loads(json.dumps(state["profile"]))
    assert saved == validate_profile(saved)
    assert [s["color"] for s in saved["samples"]] == ["R", "G", "B"]
    assert [s["rgb"] for s in saved["samples"]] == list(SWATCHES)
    moved = g.process(frame([180, 180, 180]), 14.)
    assert moved["profile"] == saved and moved["h"] is None and moved["rgb"] == [180] * 3
    g.undo()
    assert g.profile is None and len(g.samples) == 2
    assert hold(g, hue(95), 16.)["profile"]["samples"][2]["h"] == 95
    assert saved["samples"][2]["h"] == 98
    return saved


def test_rejections():
    g = HueCalibration()
    # 灰桌、手指、暖色木桌、暗部、乱序、红蓝混色及手指遮挡。
    mixed = hue(178)
    mixed[:, 960:] = hue(98)[:, 960:]
    finger = hue(178)
    finger[512:568, 932:946] = [107, 126, 178]
    for i, image in enumerate((frame([176] * 3), frame([212, 146, 113]), hue(10, 210, 62),
                               hue(3, 204, 44), hue(177, 170, 25), hue(84), hue(98), mixed, finger)):
        state = hold(g, image, i * 2.)
        assert not state["samples"] and state["progress"] == 0, state
    for i in range(10):
        state = g.process(hue(178, v=170 + 45 * (i % 2)), 20 + .18 * i)
        assert not state["captured"]
    image = hue(178)
    for i in range(4):
        assert not g.process(image, 22 + i * .3)["captured"]
    assert g.process(image, 24.)["progress"] == 0  # 断流
    assert g.process(image, 24.)["progress"] == 0  # 重复时间戳
    g.interrupt()
    for i, h in enumerate((176, 178, 0, 179, 178)):
        state = g.process(hue(h), 25 + .2 * i)
    assert state["captured"] and state["samples"][0]["h"] == 178
    assert hold(g, hue(85), 26.)["captured"]
    assert not hold(g, hue(91), 27.)["captured"]  # 绿蓝过近
    assert hold(g, hue(95), 28.)["captured"]


def test_ranges(profile):
    # 只调用检测器的纯颜色方法，无需初始化镜头、桌码或 OpenCL。
    detector = Detector.__new__(Detector)
    for red, green, blue in ((176, 84, 98), (0, 76, 95), (178, 85, 100), (160, 88, 136)):
        data = deepcopy(profile)
        for sample, h in zip(data["samples"], (red, green, blue)):
            sample["h"] = h
        detector.set_hue_profile(data)
        hsv = np.zeros((3, 180, 3), np.uint8)
        hsv[:, :, 0] = np.arange(180)
        hsv[0, :, 1:] = [93, 33]
        hsv[1, :, 1:] = [92, 255]
        hsv[2, :, 1:] = [255, 32]
        masks = dict(detector.color_masks(hsv))
        assert np.max(np.sum(list(masks.values()), axis=0)) == 255
        for color, h in zip("RGB", (red, green, blue)):
            assert masks[color][0, h] == 255 and not masks[color][1:].any()
            assert np.count_nonzero(masks[color]) >= 10
        if red != 160:
            assert np.all(masks["R"][0, [176, 178, 179, 0]])
            assert np.all(masks["G"][0, 76:86]) and np.all(masks["B"][0, 95:101])


def test_validation(profile):
    bad = [None, {}, [], {"version": True, "samples": profile["samples"]},
           {"version": 1, "samples": profile["samples"][:2]}]
    for key, value in (("h", 180), ("h", -1), ("h", 90), ("h", 98.0), ("s", 92),
                       ("v", 32), ("rgb", [256, 4, 6]), ("rgb", [1, 2, True]), ("color", "R")):
        altered = deepcopy(profile)
        altered["samples"][2][key] = value
        bad.append(altered)
    for data in bad:
        try:
            validate_profile(data)
        except ValueError:
            continue
        raise AssertionError(f"误收无效配置 {data}")


def replay_pocket3():
    # 当天棋盘原图右下角也拍到了三个顶面。只回放色块，不改写原图。
    folder = ROOT.parent / "Pocket3/images/calibration_20261214_122125_412375"
    paths = [folder / f"pose_{i:02}.png" for i in range(1, 19)]
    if not all(path.is_file() for path in paths):
        return
    patches = [[], [], []]
    for path in paths:
        image = read_image(path)
        for views, (x, y) in zip(patches, ((1834, 796), (1856, 924), (1870, 1030))):
            views.append(image[y-28:y+28, x-28:x+28].copy())
    g = HueCalibration()
    image = np.full((1080, 1920, 3), 175, np.uint8)
    for j, views in enumerate(patches):
        for i, patch in enumerate(views):
            image[512:568, 932:988] = patch
            state = g.process(image, j * 2 + i * .05)
            assert state["captured"] == (i == 16), state
    hues = [s["h"] for s in g.profile["samples"]]
    assert hues == [176, 84, 98]
    print("Pocket 3 RGB patches", hues)


if __name__ == "__main__":
    profile = test_capture()
    test_rejections()
    test_ranges(profile)
    test_validation(profile)
    replay_pocket3()
    print("hue calibration OK", hue_ranges(profile))
