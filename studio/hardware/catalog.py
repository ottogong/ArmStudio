"""Desktop driver registrations. Enumeration is explicit and never opens a device."""
from dataclasses import dataclass
from typing import Callable
from .mock import MockRobotDriver
from .cartesian import VirtualCartesianRobot, ID
from .xh09 import XH09Driver, ports
from .d2f import D2FDriver
from .d2f_model import ELBOW_ID, ID as FEEDBACK_ID


@dataclass(frozen=True)
class Registration:
    label: str
    create: Callable
    discover: Callable | None = None


DRIVERS = {
    "mock": Registration("MockRobot", lambda _: MockRobotDriver()),
    ID: Registration("VirtualCartesianRobot", lambda _: VirtualCartesianRobot()),
    "xh09": Registration("XH09", XH09Driver, ports),
    FEEDBACK_ID: Registration("XH09 · J1 · MT6701 (D2F2 / D2F3 / D2F4)", D2FDriver, ports),
    ELBOW_ID: Registration("XH09 · J2 · MT6701 (D2F4)", lambda port: D2FDriver(port, elbow=True), ports),
}
