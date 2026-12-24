"""用角度演示量化误差。这里的格距只用于数学练习。"""
from math import isfinite


def nearest_step(angle_deg: float, spacing_deg: float) -> float:
    """求最近的刻度，单位为度。恰好在两个刻度中间时选择偶数序号。"""
    if not isfinite(angle_deg) or not isfinite(spacing_deg) or spacing_deg <= 0:
        raise ValueError("角度需有限，格距需有限且大于零")
    index = round(angle_deg / spacing_deg)
    snapped = index * spacing_deg
    return snapped
