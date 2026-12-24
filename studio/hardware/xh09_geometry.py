"""Exact D2V15 tables, recomputed independently of USB from the bench geometry."""
from math import acos, atan2, cos, degrees, floor, hypot, radians, sin, sqrt, tau


FRAME_US = 2500
PAUSE_FRAMES = 260
STEPS_PER_TURN = 11200


def _steps(angle):
    """Quantize a relative rotation in radians, rounding ties away from zero."""
    n = floor(abs(angle) * STEPS_PER_TURN / tau + .5)
    return -n if angle < 0 else n


def plan_line(distance_mm, angle_deg):
    """World +X is 0 degrees, positive counterclockwise viewed from above.

    Index 0 is the stationary pose (0°, 90°). Each later index is the state
    after one more frame. The angle of the unactuated wrist follows J1 + J2.
    """
    if (type(distance_mm) is not int or distance_mm not in (10, 35)
            or type(angle_deg) is not int or not 0 <= angle_deg < 360):
        raise ValueError("Expected 10 or 35 mm and an integer angle from 0 to 359 degrees")
    n = 480 if distance_mm == 10 else 1000
    direction = radians(angle_deg)
    dx, dy = distance_mm*cos(direction), distance_mm*sin(direction)
    positions = [(0, 0)]
    for k in range(1, n+1):
        u = k/n
        s = u**3 * (10 + u*(-15 + 6*u))
        x, y = 300 + dx*s, 250 + dy*s  # Relative to the base at world (0, -150).
        j2 = acos((x*x+y*y-300**2-250**2)/(2*300*250))
        j1 = atan2(y, x) - atan2(250*sin(j2), 300+250*cos(j2))
        positions.append((_steps(j1), _steps(j2-tau/4)))
    positions.extend([positions[-1]] * PAUSE_FRAMES)
    positions.extend(positions[n-1::-1])
    counts = [(0, 0)]
    for a, b in zip(positions, positions[1:]):
        p, q = abs(b[0]-a[0]), abs(b[1]-a[1])
        if p > 1 or q > 1:
            raise ValueError("More than one pulse per axis in a frame")
        counts.append((counts[-1][0]+p, counts[-1][1]+q))
    return dict(frames=len(positions)-1, positions=positions, counts=counts,
                target_xy=(300+dx, 100+dy), target_angles=(degrees(j1), degrees(j2)),
                yaw_delta=degrees(j1+j2-tau/4), frame_us=FRAME_US, leg_frames=n)


def plan_circle(radius, quintic):
    """D2V15 circle_table.py. Return position and both STEP totals after each frame."""
    if (type(radius) is not int or radius not in (5, 8, 100)
            or type(quintic) is not bool or (radius == 100 and not quintic)):
        raise ValueError("Unsupported circle preset")
    frames = 13800 if radius == 100 else radius * (120 if quintic else 64)
    frame_us = 2000 if radius == 100 else (8000 if quintic else 12500)
    positions, counts = [(0, 0)], [(0, 0)]
    for i in range(1, frames + 1):
        u = i / frames
        t = tau * (u**3 * (10 + u * (-15 + 6 * u)) if quintic else u)
        x = 300 + radius * (cos(t) + sin(t) - 1) / sqrt(2)
        y = 250 + radius * (sin(t) - cos(t) + 1) / sqrt(2)
        j2 = acos((hypot(x, y)**2 - 300**2 - 250**2) / (2 * 300 * 250))
        j1 = atan2(y, x) - atan2(250 * sin(j2), 300 + 250 * cos(j2))
        steps = tuple(round(angle * 56 / 1.8) for angle in (degrees(j1), degrees(j2) - 90))
        p, q = abs(steps[0] - positions[-1][0]), abs(steps[1] - positions[-1][1])
        if max(p, q) > 1:
            raise ValueError("More than one pulse per axis in a frame")
        counts.append((counts[-1][0] + p, counts[-1][1] + q))
        positions.append(steps)
    return dict(frames=frames, positions=positions, counts=counts, frame_us=frame_us)
