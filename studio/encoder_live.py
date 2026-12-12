"""Two-axis receiver comparison. The live engine is a read-only source of qpos."""
from bisect import bisect_right
from dataclasses import dataclass
import json
from math import degrees, pi, radians, sin
from time import monotonic

import mujoco as mj
import serial

from .board_feedback import AXES, BoardFeed, COUNTS, raw_reading
from .encoder_pose import AxisCalibration, calibration_model


# Dedicated software fixture. Its anchor and directions must not transfer to a serial device.
DEMO_ID = "双轴软件回环"
DEMO_AXES = {"J1": AxisCalibration(16380,30,1), "J2": AxisCalibration(8000,95,-1)}


class DemoReceiver:
    """An actual in-memory pySerial round trip, never parameterized by a device name."""
    def __init__(self):
        self.wire = serial.serial_for_url("loop://", baudrate=115200, timeout=0, write_timeout=.25)
        self.feed = BoardFeed("loop://")
        self.feed.open()
        self.start = monotonic()
        self.last_ms = None

    def sample(self):
        ms = int((monotonic()-self.start)*1000)
        if self.last_ms == ms:
            return
        self.last_ms = ms
        frame = {"source":"r2_mt6701", "ms":ms & 0xffffffff}
        phase = ms*pi/3200
        for name,delta in (("J1",24*sin(phase)),("J2",-40*sin(phase*1.5))):
            anchor = DEMO_AXES[name]
            raw = (anchor.raw + round(delta*COUNTS/360)*anchor.direction) % COUNTS
            frame[name] = dict(raw=raw,deg=round(raw*360/COUNTS,4),ok=True,i2c_status=0)
        message = (json.dumps(frame,separators=(",",":"))+"\n").encode()
        if self.wire.write(message) != len(message):
            raise OSError("软件回环写入不完整")
        self.feed.receive(self.wire.read(len(message)),monotonic())

    def close(self):
        self.feed.close()
        self.wire.close()


@dataclass(frozen=True)
class Observation:
    status: str
    board_ms: int | None
    segment: int
    age_s: float | None
    # Each value is (raw, diagnostic). Only validated, fresh counts can be mapped.
    readings: dict
    detail: str = ""

    @classmethod
    def live(cls, feed):
        return cls.from_snapshot(feed.snapshot())

    @classmethod
    def from_snapshot(cls, snap):
        values = {n:(item["raw"],item["reason"]) for n,item in snap["axes"].items()}
        return cls(snap["status"],snap["board_ms"],snap["segment"],snap["age_s"],values,snap["reason"])

    @classmethod
    def replay(cls, section, segment, seconds):
        row,reason = section.at(seconds)
        i = bisect_right(section.times, seconds + 1e-10) - 1
        stamp = section.times[i] if i >= 0 else None
        if row is None:
            values = {n:(None,reason) for n in AXES}
            status = "stale"
        else:
            values = {n:raw_reading(row,n) for n in AXES}
            count = sum(raw is not None for raw,_ in values.values())
            status = ("invalid","partial","fresh")[count]
        return cls(status,None if stamp is None else round(stamp*1000),segment,
                   None if stamp is None else max(0.,seconds-stamp),values,reason)

    def angles(self, axes, limits):
        angles, reasons = {}, {}
        for name,(raw,why) in self.readings.items():
            if raw is None:
                reasons[name] = why
            elif name not in axes:
                reasons[name] = "未标定"
            else:
                value = axes[name].decode(raw,limits[name])
                if value is None:
                    reasons[name] = "限位内无唯一解"
                else:
                    angles[name] = radians(value)
        return angles, reasons


class Comparison:
    """Read both positions in one UI turn. No interpolation of the observed arm."""
    def __init__(self, engine):
        self.calibration = calibration_model(engine)
        self.engine = engine
        self.data = mj.MjData(engine.model)
        self.joints = engine._joints
        self.anchors = [self.joints[n].index for n in AXES]
        self.wrist = self.joints.get("J3")

    def _points(self):
        # mj_kinematics updates joint anchors but not sites. fwdPosition also updates tip.
        mj.mj_fwdPosition(self.engine.model,self.data)
        points = [self.data.xanchor[j].copy() for j in self.anchors]
        end = (self.data.xanchor[self.wrist.index] if self.wrist is not None
               else self.data.site_xpos[self.engine._tip])
        return [tuple(float(v) for v in xyz) for xyz in (*points,end)]

    def sample(self, observation, axes):
        self.data.qpos[:] = self.engine.data.qpos
        actual = {n:float(self.data.qpos[self.joints[n].q]) for n in AXES}
        measured, reasons = observation.angles(axes,self.calibration.limits)
        simulation = self._points()
        positions = None
        if all(n in measured for n in AXES):
            for name,value in measured.items():
                self.data.qpos[self.joints[name].q] = value
            positions = self._points()
        return dict(sim_s=float(self.engine.data.time),simulated=actual,angles=measured,reasons=reasons,
                    delta_deg={n:degrees(q-actual[n]) for n,q in measured.items()},
                    sim_xyz=simulation,observed_xyz=positions)
