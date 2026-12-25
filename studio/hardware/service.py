"""One device owner per project. No GUI callbacks, motion queue or implicit retries."""
from collections import deque
from concurrent.futures import Future
from copy import deepcopy
from datetime import datetime, timezone
from itertools import islice
import json
import os
from threading import Condition, Event, Thread
from time import perf_counter as monotonic
from uuid import uuid4

from .contracts import DeviceError, DeviceState as State, RobotDriver
from .ports import PortLease
from .profiles import default_profile, validate_profile


def _operation():
    # Once handed to this service cancellation has to go through the stop path.
    future = Future()
    future.set_running_or_notify_cancel()
    return future


def _empty():
    return dict(telemetry={}, commanded_deg={}, measured_deg={}, commanded_mm={}, measured_mm={},
                sample_time_s=None, aligned=False, pulses={}, measurement_source="",
                host_s=None, action="", params={}, motion_id="")


class HardwareService:
    """Snapshots never perform I/O. Only the worker owns and calls the live link."""

    def __init__(self, driver: RobotDriver | None = None):
        from .mock import MockRobotDriver
        self._cv = Condition()
        self._records = deque(maxlen=30000)
        self._sequence = 0
        self._profiles = {}
        self._thread = self._owner = None
        self._state = State.DISCONNECTED
        self._permission = False
        self._fault = self._error = self._connection = ""
        self._sample = _empty()
        self.select(driver or MockRobotDriver())

    def select(self, driver: RobotDriver):
        with self._cv:
            if self._thread is not None:
                raise DeviceError("busy")
            self._driver = driver
            self._outcomes = deque(maxlen=100)
            self._caps = deepcopy(driver.capabilities())
            self._profile_key = self._caps["id"], tuple(self._caps["joints"])
            if self._profile_key not in self._profiles:
                self._profiles[self._profile_key] = default_profile(*self._profile_key)
            self._clear(State.DISCONNECTED)
            self._connection = ""

    def capabilities(self):
        with self._cv:
            return deepcopy(self._caps)

    def presets(self):
        with self._cv:
            return deepcopy(self._driver.presets())

    def motion_profile(self):
        with self._cv:
            return deepcopy(self._profiles[self._profile_key])

    def set_motion_profile(self, profile):
        with self._cv:
            candidate = deepcopy(profile)
            validate_profile(candidate, *self._profile_key)
            self._profiles[self._profile_key] = candidate

    def status(self):
        with self._cv:
            mask = self._sample["telemetry"].get("enabled")
            drives = self._caps.get("drive_names", self._caps["joints"])
            active = None if mask is None else [
                name for i, name in enumerate(drives) if mask & (1 << i)]
            return dict(state=self._state.value, device_id=self._caps["id"], port=self._driver.port,
                        is_mock=self._caps["is_mock"], connection_id=self._connection,
                        active_drives=active, planar_axes=list(self._caps.get("planar_axes", [])),
                        axis_units={k: v["unit"] for k, v in self._caps.get("axes", {}).items()},
                        enabled=self._permission, script_owned=self._owner is not None,
                        error_code=self._error, fault=self._fault, **deepcopy(self._sample))

    def joints(self):
        with self._cv:
            result = {}
            for name in self._caps["joints"]:
                unit = self._caps.get("axes", {}).get(name, {}).get("unit", "deg")
                result[name] = {key: self._sample.get(key, {}).get(name)
                                for key in ("commanded_"+unit, "measured_"+unit, "pulses")}
            return result

    def _record(self, event, **data):
        self._sequence += 1
        if event != "sample" or data.get("host_s") is None:
            data["host_s"] = monotonic()
        self._records.append(dict(event=event, seq=self._sequence, timestamp=datetime.now(
            timezone.utc).isoformat(timespec="milliseconds"), **data))

    def log_wire(self, direction, text):
        with self._cv:
            self._record(direction, host_s=monotonic(), text=text, connection_id=self._connection,
                         device_id=self._caps["id"], is_mock=self._caps["is_mock"])

    def records(self, *, tail=None):
        # Stored rows are immutable after append. Never hold the I/O lock while copying a capture.
        with self._cv:
            if tail is None:
                rows = list(self._records)
            else:
                rows = list(islice(reversed(self._records), tail))[::-1]
        return deepcopy(rows)

    def record_count(self):
        with self._cv:
            return self._sequence

    def outcomes(self):
        """Completed motions on this connection, surviving release and panel changes."""
        with self._cv:
            rows = tuple(self._outcomes)
        return deepcopy(rows)

    def recent_events(self, wire, limit, since):
        with self._cv:
            rows = list(islice(reversed(self._records), limit))
        for row in reversed(rows):
            if row["seq"] > since and (row["event"] in ("tx", "rx")) == wire:
                detail = row.get("text") or " ".join(str(row[k]) for k in (
                    "state", "action", "params", "pulses", "fault") if row.get(k))
                yield dict(timestamp=row["timestamp"], event=row["event"], seq=row["seq"], summary=detail)

    def export_records(self, path, *, wire=False):
        from ..project import atomic_write
        with self._cv:
            rows = list(self._records)
        raw = "".join(json.dumps(row, allow_nan=False, ensure_ascii=False)+"\n" for row in rows
                      if (row["event"] in ("tx", "rx")) == wire)
        atomic_write(path, raw.encode("utf-8"))

    def _clear(self, state, code="", fault=""):
        self._state, self._error, self._fault = state, code, fault
        self._permission = False
        self._owner = None
        self._sample = _empty()

    def connect(self):
        with self._cv:
            if os.environ.get("ARMSTUDIO_EXPERIMENT_WORKER") == "1":
                raise DeviceError("experiment_offline")
            if self._thread is not None:
                raise DeviceError("busy")
            self._clear(State.CONNECTING)
            self._outcomes.clear()
            self._connection = uuid4().hex
            self._job = self._halt = None
            self._closing = False
            self._cancel = Event()
            self._ready, self._closed = _operation(), _operation()
            self._driver.log = self.log_wire
            self._thread = Thread(target=self._run, daemon=True, name="ArmStudio device")
            self._thread.start()
            return self._ready

    def disconnect(self):
        with self._cv:
            if self._thread is None:
                done = Future()
                done.set_result(self.status())
                return done
            self._closing = True
            self.stop()
            return self._closed

    def close(self):
        # Only at project teardown. A disconnected service never opens a port.
        self.disconnect().result(timeout=4)

    def enable(self, enabled):
        with self._cv:
            if enabled is False:
                return self.stop()
            if enabled is not True or self._state != State.CONNECTED or self._owner is not None:
                raise DeviceError("busy")
            self._permission = True
            self._error = self._fault = ""
            self._record("enabled", **self.status())

    def claim_script(self):
        """A non-serializable grant for a single script run, never passed to the child."""
        with self._cv:
            self._check_owner(None)
            if self._caps.get("manual_only"):
                raise DeviceError("unsupported")
            if self._state != State.CONNECTED:
                raise DeviceError("busy")
            self._owner = object()
            self._record("script_claim", **self.status())
            return self._owner

    def end_script(self, grant):
        with self._cv:
            if grant is not None and grant is self._owner:
                self.stop()

    def owns(self, grant):
        with self._cv:
            return grant is not None and grant is self._owner and self._permission

    def _check_owner(self, grant):
        if not self._permission or self._owner is not grant:
            raise DeviceError("permission")

    def check_start(self, action, params, *, grant=None):
        """Read-only check for UI and script requests. Recheck atomically at dispatch."""
        with self._cv:
            self._check_owner(grant)
            if self._state not in (State.CONNECTED, State.HOLDING) or self._job or self._halt:
                raise DeviceError("busy")
            if action not in self._caps["actions"] or action in ("stop", "release"):
                raise DeviceError("unsupported", str(action))
            if type(params) is not dict or params.get("confirmed") is not True:
                raise DeviceError("confirmation")
            holding = self._state == State.HOLDING
            if action == "hold":
                if holding or set(params) != {"confirmed"}:
                    raise DeviceError("busy")
            else:
                self._driver.validate(action, params, holding)
                precondition = getattr(self._driver, "check_snapshot", None)
                if precondition:
                    precondition(action, params, self._sample["telemetry"])

    def start(self, action, params, *, grant=None):
        params = deepcopy(params)
        with self._cv:
            self.check_start(action, params, grant=grant)
            self._cancel = Event()
            future = _operation()
            self._job_profile = self.motion_profile()
            self._job = action, params, future
            self._state = State.RUNNING
            self._sample = _empty()
            self._sample.update(action=action, params=params, motion_id=uuid4().hex)
            self._record("request", **self.status())
            self._cv.notify_all()
            return future

    def release(self, *, grant=None):
        with self._cv:
            if grant is not None:
                self._check_owner(grant)
            elif self._owner is not None:
                return self._interrupt("stop")
            return self._interrupt("release")

    def stop(self, *, grant=None):
        with self._cv:
            if grant is not None:
                self._check_owner(grant)
            return self._interrupt("stop")

    def _interrupt(self, operation):
        # Manual stop always overrides ownership. Stop revokes the grant immediately.
        if operation == "stop" or self._state in (State.RUNNING, State.STOPPING):
            self._permission, self._owner = False, None
        if self._thread is None:
            done = Future()
            done.set_result(self.status())
            return done
        if not self._halt:
            self._halt = operation, _operation()
            self._record(operation, **self.status())
        self._state = State.STOPPING
        self._sample = _empty()
        self._cancel.set()
        self._cv.notify_all()
        return self._halt[1]

    def _observe(self, data, *, progress=False, polling=False):
        with self._cv:
            if self._halt or (polling and self._job):
                # Never apply stale state to a new request or an interrupt. A
                # buffered driver can retain timestamped samples without I/O.
                defer = getattr(self._driver, "defer_capture", None)
                if defer:
                    defer(data)
                return
            if not progress:
                self._state = State.HOLDING if data["holding"] else State.CONNECTED
            reason = data.get("reason")
            if reason != self._sample["telemetry"].get("reason"):
                if reason == "EXPIRED":
                    self._clear(State.CONNECTED, "expired")
                elif reason in ("INVALID", "TIMEOUT", "PINS"):
                    self._clear(State.CONNECTED, "last_fault", reason)
            sample = self._sample
            sample.update(host_s=monotonic(), telemetry=deepcopy(data))
            if self._caps.get("observe_idle") or (sample["action"] and sample["action"] != "hold"):
                sample.update(self._driver.observation(sample["action"], sample["params"], data))
            self._record("sample", **self.status())

    def _work(self):
        driver = self._driver
        self._observe(driver.connect())
        with self._cv:
            self._ready.set_result(self.status())
        while True:
            with self._cv:
                interval = driver.hold_poll_s if self._state == State.HOLDING else driver.idle_poll_s
                self._cv.wait_for(lambda: self._job or self._halt, timeout=interval)
                halt, job = self._halt, self._job
            if halt:
                operation, future = halt
                data = driver.release() if operation == "release" else driver.stop()
                with self._cv:
                    self._halt = None
                    self._sample = _empty()
                    self._observe(data)
                    if job:
                        self._job = None
                        job[2].set_exception(DeviceError("cancelled"))
                    future.set_result(self.status())
                    if self._closing:
                        return
                continue
            if not job:
                self._observe(driver.status(), polling=True)
                continue
            action, params, future = job
            try:
                if action == "hold":
                    data = driver.hold(self._cancel)
                else:
                    def progress(frame):
                        self._observe(frame, progress=True)
                    with_profile = getattr(driver, "execute_profile", None)
                    if with_profile:
                        data = with_profile(action, params, self._cancel, progress, self._job_profile)
                    else:
                        data = driver.execute(action, params, self._cancel, progress)
            except InterruptedError:
                if not self._cancel.is_set():
                    raise
                continue
            with self._cv:
                self._observe(data)
                if not self._halt:
                    if action != "hold":
                        self._outcomes.append((action, params, self._sample["telemetry"]))
                    self._job = None
                    future.set_result(self.status())

    def _run(self):
        lease = PortLease(self._driver.port)
        error = None
        acquired = False
        try:
            lease.acquire()
            acquired = True
            self._work()
        except Exception as exc:
            error = exc
        finally:
            try:
                if acquired:
                    self._driver.disconnect()
            except Exception as exc:
                error = error or exc
            finally:
                lease.release()
            with self._cv:
                if error is not None:
                    code = getattr(error, "code", None) or (
                        "timeout" if isinstance(error, TimeoutError) else
                        "invalid" if isinstance(error, ValueError) else "communication")
                    self._clear(State.FAULT, code, str(error))
                    self._record("fault", **self.status())
                else:
                    self._clear(State.DISCONNECTED)
                    self._record("disconnected", **self.status())
                closed, finished = self._closed, self.status()
                pending = self._ready, self._job and self._job[2], self._halt and self._halt[1]
                self._thread = None
            for f in pending:
                if f and not f.done():
                    f.set_exception(DeviceError(finished["error_code"] or "cancelled", finished["fault"]))
            closed.set_result(finished)
