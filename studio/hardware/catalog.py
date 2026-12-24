"""Desktop driver registrations. Enumeration is explicit and never opens a device."""
from dataclasses import dataclass
from typing import Callable
from .mock import MockRobotDriver
from .cartesian import VirtualCartesianRobot, ID
from .xh09 import XH09Driver, ports


@dataclass(frozen=True)
class Registration:
    label: str
    create: Callable
    discover: Callable | None = None


DRIVERS = {
    "mock": Registration("MockRobot", lambda _: MockRobotDriver()),
    ID: Registration("VirtualCartesianRobot", lambda _: VirtualCartesianRobot()),
    "xh09": Registration("XH09", XH09Driver, ports),
}
