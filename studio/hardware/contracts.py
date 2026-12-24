"""Qt-free device contract. Only the device worker may call transport methods."""
from enum import StrEnum
from threading import Event
from typing import Callable, Protocol


class DeviceState(StrEnum):
    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    HOLDING = "holding"
    RUNNING = "running"
    STOPPING = "stopping"
    FAULT = "fault"


class DeviceError(RuntimeError):
    def __init__(self, code, detail=""):
        self.code, self.detail = code, detail
        super().__init__(code + (" · " + detail if detail else ""))


class RobotDriver(Protocol):
    port: str
    log: Callable[[str, str], None]
    idle_poll_s: float
    hold_poll_s: float
    def capabilities(self) -> dict: ...
    def presets(self) -> dict: ...
    def validate(self, action: str, params: dict, holding: bool) -> None: ...
    def connect(self) -> dict: ...
    def status(self) -> dict: ...
    def hold(self, cancel: Event) -> dict: ...
    def execute(self, action: str, params: dict, cancel: Event, progress: Callable[[dict], None]) -> dict: ...
    def observation(self, action: str, params: dict, data: dict) -> dict: ...
    def release(self) -> dict: ...
    def stop(self) -> dict: ...
    def disconnect(self) -> None: ...
