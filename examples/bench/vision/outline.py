"""在视觉实验室点击“加载 Python 处理器”打开本文件。"""
import cv2 as cv


def process_frame(bgr, info):
    gray = cv.cvtColor(bgr, cv.COLOR_BGR2GRAY)
    edges = cv.Canny(gray, 70, 160)
    bgr[edges > 0] = (70, 255, 70)
    result = {"time_s": info["time"], "edge_pixels": int(cv.countNonZero(edges))}
    return bgr, result
