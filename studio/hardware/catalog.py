"""Desktop driver registrations. Enumeration is explicit and never opens a device."""
from dataclasses import dataclass
from typing import Callable
from .mock import MockRobotDriver
from .xh09 import XH09Driver, ports


@dataclass(frozen=True)
class Registration:
    label: str
    create: Callable
    discover: Callable | None = None


DRIVERS = {
    "mock": Registration("MockRobot", lambda _: MockRobotDriver()),
    "xh09": Registration("XH09", XH09Driver, ports),
}


def large_circle(operation, params):
    return operation == "test_circle" and params.get("radius") == 100


def confirmation_id(operation, params):
    if operation == "hold":
        return "confirm_hold"
    if operation == "test_leg" and params["direction"] == "B":
        return "confirm_back"
    if operation == "test_joint":
        return "confirm_joint"
    return "confirm_pose"
