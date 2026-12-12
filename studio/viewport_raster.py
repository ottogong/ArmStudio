"""调整自由视口的实际 RGB 绘制区域。模型离屏缓冲按创建模型时的最大尺寸分配。"""
import mujoco as mj


def resize_region(renderer, width, height):
    """复用已分配的 classic Renderer；布局不同的后端沿用重新创建流程。"""
    rect = getattr(renderer, "_rect", None)
    # MuJoCo 目前没有公开的 Renderer.resize。将这三处版本相关的字段集中在这里。
    if not isinstance(rect, mj.MjrRect) or not hasattr(renderer, "_width") or not hasattr(renderer, "_height"):
        return False
    bounds = renderer.model.vis.global_
    if width > bounds.offwidth or height > bounds.offheight:
        return False
    rect.width, rect.height = width, height
    renderer._width, renderer._height = width, height
    return True
