"""用已知几何或四码齐全的照片，对照不同遮码组合，不操作相机。"""
from pathlib import Path
import argparse
import sys

import cv2 as cv
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio.desk_cv.receiver import DeskMarkers, DeskTracker, UsbDetector
from studio.desk_cv.three_tags import estimate
from studio.pocket_vision import CALIBRATION, DESK, MARKERS, TopPlane, load_calibration
from studio.vision import read_image


def reference():
    # 以左上、右上、右下、左下的次序构造真实黑框，独立于求解器的外角表。
    k, d = load_calibration(CALIBRATION)
    pose = TopPlane(k, d, np.array([[np.pi], [0.], [0.]]), np.array([[0.], [150.], [520.]]))
    boxes = {}
    for tag, x, y, corner in [(7,-240,340,2), (8,-240,0,1), (9,200,0,0), (10,200,340,3)]:
        shape = [(x,y), (x+40,y), (x+40,y-40), (x,y-40)]
        offset = dict(MARKERS)[tag]-corner
        boxes[tag] = np.roll((pose.pixels(shape, 0.)-.5)/2, offset, axis=0).astype("float32")
    return boxes


def from_image(image):
    photo = read_image(image)
    assert photo.shape[:2] == (1080, 1920)
    markers = DeskMarkers(UsbDetector().markers)
    markers.frame = photo
    small = cv.resize(photo, (960, 540), interpolation=cv.INTER_AREA)
    markers.detectMarkers(cv.cvtColor(small, cv.COLOR_BGR2GRAY))
    return {k:v[0] for k,v in markers.visible.items()}


def compare(tags, intrinsics):
    matrix, distortion = load_calibration(intrinsics)
    points = np.array([tags[k][j] for k, j in MARKERS], float)*2 + .5
    ok, rot, trans = cv.solvePnP(DESK, points, matrix, distortion)
    assert ok
    full = TopPlane(matrix, distortion, rot, trans)
    xy = np.mgrid[-200.:201.:40., 0.:301.:30.].reshape(2,-1).T
    pixels = full.pixels(xy)
    errors = []
    for key, _ in MARKERS:
        partial = {k:v for k,v in tags.items() if k != key}
        result = estimate(partial, matrix, distortion)
        assert result is not None, key
        plane, overlay = result
        for i, (k, _) in enumerate(MARKERS):
            if k != key:
                np.testing.assert_allclose(overlay[i], points[i])
        errors.append(np.linalg.norm(plane.xy(pixels)-full.xy(pixels), axis=1))
    return np.array(errors)


def transitions():
    class Visible:
        required = {7,8,9,10}

        def detectMarkers(self, _gray):
            return [tag[None] for tag in self.visible.values()], np.array(list(self.visible)), []

    d = UsbDetector(pose_interval=1)
    d.tracker, d.markers = DeskTracker(), Visible()
    def step(visible, n=1):
        d.markers.visible = visible
        for _ in range(n):
            d.update_pose(None)

    tags = reference()
    assert compare(tags, CALIBRATION).max() < .1
    three = {k:v for k,v in tags.items() if k != 7}
    # 单独用旧机位投影非对称点，避免三码、四码同时翻错仍能互相吻合。
    k, distortion = load_calibration(CALIBRATION)
    raw = TopPlane(k, distortion, np.array([[np.pi], [0.], [0.]]), np.array([[0.], [150.], [520.]]))
    observed = raw.pixels([[60., 70.], [-130., 240.], [0., 150.]])
    expected = [[-60., 230.], [130., 60.], [0., 150.]]
    rotated = UsbDetector(pose_interval=1, base_edge="7-10")
    rotated.tracker, rotated.markers = DeskTracker(), Visible()
    for visible, n in ((three, 6), (tags, 1), (three, 2), (tags, 2)):
        rotated.markers.visible = visible
        for _ in range(n):
            rotated.update_pose(None)
        np.testing.assert_allclose(rotated.plane.xy(observed), expected, atol=.1)
        np.testing.assert_allclose(rotated.plane.pixels(expected), observed, atol=.2)
        desk = [[200., 0.], [200., 300.], [-200., 300.], [-200., 0.]]
        np.testing.assert_allclose(rotated.plane.pixels(desk, 0.), rotated.pose_pixels, atol=.2)
    corrupt = {k:v.copy() for k,v in three.items()}
    corrupt[9][3] += 35
    step(corrupt, 8)
    assert d.plane is None
    d.reset_pose()
    step(three, 5)
    assert d.plane is None
    step(three)
    assert d.plane is not None and "推算" in d.pose_label() and 7 not in d.reference_tags
    step({8:tags[8], 9:tags[9]})
    assert d.plane is None
    step(three, 6)
    assert d.plane is not None
    d.tracker.cleaner.tcp_history.append((0., (0., 0.)))
    step(tags)
    assert not d.tracker.cleaner.tcp_history and len(d.reference_tags) == 4
    full = d.plane
    step(three, 9)
    assert d.plane is full and "沿用" in d.pose_label()
    step({})
    assert d.plane is full
    step({k:v + 12 for k,v in three.items()}, 10)
    assert d.plane is None
    d.reset_pose()
    step(three, 6)
    assert d.plane is not None
    step(tags)
    assert len(d.reference_tags) == 4
    print("Three-tag geometry / invalid square / stability / motion / four-tag recovery OK")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--calibration", type=Path, default=CALIBRATION)
    parser.add_argument("photos", type=Path, nargs="*")
    args = parser.parse_args()
    transitions()
    if args.photos:
        cases = []
        for photo in args.photos:
            tags = from_image(photo)
            if len(tags) == 4:
                cases.append(compare(tags, args.calibration))
        assert cases, "没有找到四码齐全的参考照片"
        print("Four-tag photos", len(cases), "cases", len(cases)*4)
        for i, (key, _) in enumerate(MARKERS):
            errors = np.array(cases)[:, i, :]
            print(f"Hold out {key}: vs full pose XY mean {errors.mean():.3f} mm, max {errors.max():.3f} mm")
