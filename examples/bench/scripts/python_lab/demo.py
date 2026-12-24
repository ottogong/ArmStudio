"""打开 step_math.py，在 return snapped 行尝试断点条件 index == 2 and angle_deg == 4.1。"""
from step_math import nearest_step


def scan(spacing_deg: float) -> float:
    largest = 0.0
    for i in range(-1800, 1801):
        angle = i / 10
        actual = nearest_step(angle, spacing_deg)
        largest = max(largest, abs(actual - angle))
    return largest


if __name__ == "__main__":
    for spacing in (2.0, 1.0, 0.5):
        print(f"格距 {spacing:.1f}°   最大采样误差 {scan(spacing):.2f}°")
