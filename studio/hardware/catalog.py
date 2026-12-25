"""Desktop driver registrations. Enumeration is explicit and never opens a device."""
from dataclasses import dataclass
from typing import Callable
from .mock import MockRobotDriver
from .cartesian import VirtualCartesianRobot, ID
from .xh09 import XH09Driver, ports
from .d2f import D2FDriver
from .d2f_model import ELBOW_ID, ID as FEEDBACK_ID
from .wg2 import WG2Driver
from .wg2_model import ID as WG2_ID
from .u3 import U3Driver, U3V2Driver
from .u3_model import ID as U3_ID, V2_ID as U3_V2_ID


@dataclass(frozen=True)
class Registration:
    label: str
    create: Callable
    discover: Callable | None = None


DRIVERS = {
    "mock": Registration("MockRobot", lambda _: MockRobotDriver()),
    ID: Registration("VirtualCartesianRobot", lambda _: VirtualCartesianRobot()),
    "xh09": Registration("XH09", XH09Driver, ports),
    FEEDBACK_ID: Registration("XH09 · J1 · MT6701 (D2F2–D2F7)", D2FDriver, ports),
    ELBOW_ID: Registration("XH09 · J2 · MT6701 (D2F4–D2F7)", lambda port: D2FDriver(port, elbow=True), ports),
    WG2_ID: Registration("XH09 · J3 + MG90S (WG2)", WG2Driver, ports),
    U3_ID: Registration("XH09 · J1 + J2 + J3 + MG90S (U3V1)", U3Driver, ports),
    U3_V2_ID: Registration("XH09 · J1 + J2 + J3 + MG90S (U3V2)", U3V2Driver, ports),
}
