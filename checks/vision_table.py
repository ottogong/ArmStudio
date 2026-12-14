"""用相机内参、原始 BGR 和真实标记坐标估计位姿；在输出阶段读取仿真真值对照。"""
import json
from math import atan2, degrees, dist
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

import cv2 as cv
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio.control import Session
from studio.pocket_vision import DESK, MARKERS, draw_desk
from studio.project import Project
from studio.vision import save_image
from studio.vision_source import Processor

# 根目录桌面交接原文指定黑框角，单位 mm。验收最大允许误差分别为
# 黑框角 2 px、相机位置 2 mm / 旋转 0.5°、方块 XY 2 mm / 朝向 1°。
EXPECTED_MARKERS = ((7,0),(8,3),(9,1),(10,0))
EXPECTED_DESK = [[-200,300,0],[-200,0,0],[200,0,0],[200,300,0]]


def verify(project, save=False):
    assert MARKERS == EXPECTED_MARKERS and np.array_equal(DESK, EXPECTED_DESK)
    with Session(project) as arm:
        marker_detector, pocket = Processor("markers"), Processor("pocket")
        for i in range(9):
            arm.wait(.05)
            frame = arm.capture("overhead")
            visual = {k:frame[k] for k in ("bgr","time","K")}
            overlay, result = pocket.apply(visual, i)
        tags_image, tags = marker_detector.apply(visual, i)
        assert sorted(tags["ids"]) == [7,8,9,10], tags
        corners = dict(zip(tags["ids"], tags["corners_px"]))
        selected = np.float64([corners[tag][corner] for tag,corner in MARKERS])
        # 单独检查 1080p 标注层，与实际求解的四个内角逐像素比对。
        detector = pocket.detector
        expected = np.float64([detector.reference_tags[k][j] for k,j in EXPECTED_MARKERS])*2+.5
        np.testing.assert_array_equal(detector.pose_pixels, expected)
        layer = np.zeros((1080,1920,3),np.uint8)
        draw_desk(layer, detector)
        for x,y in np.rint(expected).astype(int):
            assert layer[y,x].min() == 255 and layer[y,x+9,1] > 230
        for key in (8,9):
            x,y = np.rint(detector.reference_tags[key][0]*2+.5).astype(int)
            assert not layer[y-4:y+5,x-4:x+5].any()
        K = np.array(visual["K"])
        ok,r,t = cv.solvePnP(DESK, selected, K, None)
        assert ok
        R = cv.Rodrigues(r)[0]
        estimate = (-R.T@t).ravel()
        true_w2c = np.array(frame["T_camera_world"])
        truth = 1000*np.array(frame["T_world_camera"])[:3,3]
        error_mm = dist(estimate, truth)
        rotation_err = degrees(np.linalg.norm(cv.Rodrigues(R@true_w2c[:3,:3].T)[0]))
        assert error_mm < 2 and rotation_err < .5
        image_xyz = DESK/1000 @ true_w2c[:3,:3].T + true_w2c[:3,3]
        px = image_xyz @ K.T
        deviations = np.linalg.norm(px[:,:2]/px[:,2:] - selected, axis=1)
        assert max(deviations) < 2
        bodies = arm.state()["objects"]
        names = {"R":"red","G":"green","B":"blue"}
        checked = {}
        for row in result["objects"]:
            name = names[row["color"]]
            assert row["stable"], row
            expected = 1000*np.array(bodies[name][:2])
            actual = [row["x_mm"], row["y_mm"]]
            mat = arm.engine.data.body("__scene_"+name).xmat.reshape(3,3)
            theta = degrees(atan2(mat[1,0],mat[0,0]))
            angle_error = abs((row["theta_deg"]-theta+45)%90-45)
            xy_error = dist(expected, actual)
            assert xy_error < 2 and angle_error < 1, (name,xy_error,angle_error)
            checked[name] = dict(estimated_xy_mm=actual,simulated_xy_mm=expected.tolist(),
                                 error_mm=xy_error,estimated_angle_deg=row["theta_deg"],
                                 simulated_angle_deg=theta,mod90_error_deg=angle_error)
        assert set(checked) == set(names.values()), (checked,result["pose"])
        if save:
            save_image(ROOT/"evidence/vision-table-raw.png",frame["bgr"])
            save_image(ROOT/"evidence/vision-table-aruco.png",tags_image)
            save_image(ROOT/"evidence/vision-table-track.png",overlay)
        return dict(sim_time_s=frame["time"],tag_ids=tags["ids"],selected_corners_px=selected.tolist(),
                    K=K.tolist(),max_corner_error_px=float(max(deviations)),
                    pnp_camera_mm=estimate.tolist(),simulated_camera_mm=truth.tolist(),
                    pnp_position_error_mm=error_mm,pnp_rotation_error_deg=rotation_err,
                    pocket_camera_mm=pocket.detector.plane.camera.tolist(),cubes=checked)


def main():
    p = Project.open(ROOT/"examples/vision_table")
    bench = verify(p,save=True)
    # 同一套像素算法还须识别被蓝灰天空外轮廓包围的桌面内独立蓝色分量。
    with TemporaryDirectory() as tmp:
        dark = p.save_as(Path(tmp)/"dark_sky")
        path = dark.root / dark.data["robot"]
        tree = ET.parse(path)
        assets = tree.getroot().find("asset")
        assets.remove(assets.find("texture[@name='neutral_backdrop']"))
        tree.write(path,encoding="utf-8",xml_declaration=True)
        regression = verify(dark)
    report = json.dumps(dict(neutral=bench,blue_gray_sky=regression),indent=2,ensure_ascii=False)
    (ROOT/"evidence/vision-table.json").write_text(report+"\n",encoding="utf8")
    print(report)


if __name__ == "__main__":
    main()
