"""Public robot proxy. The same endpoint handles in-process and F5 requests."""
from contextlib import contextmanager
from time import sleep
from .contracts import DeviceError


class Robot:
    def __init__(self, request):
        self._request = request

    def __getattr__(self, name):
        if name in ("move_joint", "move_to", "move_linear", "trajectory"):
            raise AttributeError(f"unsupported · 当前协议不支持 robot.{name}，请查看 robot.capabilities()")
        raise AttributeError(name)

    def status(self):
        """查看连接、权限、驱动状态与最后一次主机接收时间。只读。"""
        return self._request("status", {})

    def capabilities(self):
        """查看所选设备、关节、通信方式与动作 ID。"""
        return self._request("capabilities", {})

    def joints(self):
        """按轴名读取指令、测量和脉冲数。旋转轴为 deg，直线轴为 mm。"""
        return self._request("joints", {})

    def motion_profile(self):
        """读取当前离线规划参数的副本，修改副本不会改变设备。"""
        return self._request("motion_profile", {})

    def presets(self):
        """查看可选字段。字段组合仍须通过设备校验。"""
        return self._request("presets", {})

    def _sync(self, name, params):
        self._request(name, params)
        return self.wait()

    def hold(self, *, confirmed=False):
        """确认本次励磁并等待回执。固定起姿动作另需静置至少 1 秒。"""
        return self._sync("hold", dict(confirmed=confirmed))

    def release(self):
        """要求驱动释放并等待确认。运行中会中止动作。"""
        return self._sync("release", {})

    def stop(self):
        """请求软件中止并撤销授权，等待回执。不能代替硬件急停。"""
        return self._sync("stop", {})

    def wait(self):
        """按主机时间等待本次动作回执。出错时抛异常，不自动重试。"""
        while True:
            status = self._request("_result", {})
            if status is not None:
                return status
            sleep(.025)

    def execute(self, action, *, confirmed=False, **params):
        """按设备声明的动作名和字段调用一次。通过 robot.wait() 取得结果。"""
        if type(action) is not str or action not in self.capabilities()["motion_modes"]:
            raise DeviceError("unsupported", str(action))
        return self._request(action, dict(params, confirmed=confirmed))

    def test_line(self, angle, distance, *, confirmed=False):
        """固定起姿往返。方向 0～359 整数度，距离 10 或 35 mm。需新保持。"""
        return self._request("test_line", dict(angle=angle, distance=distance, confirmed=confirmed))

    def test_circle(self, radius, curve, *, mounted, confirmed=False, large_confirmed=False):
        """半径 mm。大圆需独立确认，装配时先验证 8 mm 五次小圆。"""
        p = dict(radius=radius, curve=curve, mounted=mounted, confirmed=confirmed)
        if large_confirmed is not False:
            p["large_confirmed"] = large_confirmed
        return self._request("test_circle", p)

    def test_joint(self, axis, direction, count, period_ms, curve, *, both, confirmed=False):
        """短程往返。轴号、A/B、脉冲数、间隔 ms、曲线与保持状态须匹配。"""
        return self._request("test_joint", dict(axis=axis, direction=direction, count=count,
                             period_ms=period_ms, curve=curve, both=both, confirmed=confirmed))

    def test_elbow(self, count, period_ms, curve, *, confirmed=False):
        """肘轴往返。脉冲数 160 或 1400，峰值间隔 ms。需新保持。"""
        return self._request("test_elbow", dict(count=count, period_ms=period_ms,
                             curve=curve, confirmed=confirmed))

    def test_leg(self, direction, period_ms, curve, *, confirmed=False):
        """肩轴单程 90°。板端指定 A/B 方向，峰值间隔 ms。需新保持。"""
        return self._request("test_leg", dict(direction=direction, period_ms=period_ms,
                             curve=curve, confirmed=confirmed))

    def test_sweep(self, degrees, *, confirmed=False):
        """驱动释放后肩轴一次往返，15° 或 90°。"""
        return self._request("test_sweep", dict(degrees=degrees, confirmed=confirmed))


class RobotEndpoint:
    """Host-only, bound to a single run. Never resolve arbitrary method names from IPC."""
    def __init__(self, service, grant=None, confirm=None):
        self.service, self.grant, self.confirm = service, grant, confirm
        self.pending = None

    def request(self, operation, params):
        service = self.service
        if operation in ("status", "capabilities", "joints", "motion_profile", "presets"):
            result = getattr(service, operation)()
            if operation == "status":
                result["script_allowed"] = service.owns(self.grant)
            return result
        if operation == "_result":
            if self.pending is None:
                raise DeviceError("no_action")
            if not self.pending.done():
                return None
            future, self.pending = self.pending, None
            return future.result()
        if not service.owns(self.grant):
            raise DeviceError("permission")
        if operation in ("stop", "release") and not params:
            self.pending = getattr(service, operation)(grant=self.grant)
            return
        if self.pending is not None:
            raise DeviceError("busy")
        if operation != "hold" and operation not in service.presets():
            raise DeviceError("unsupported", str(operation))
        if type(params) is not dict or params.get("confirmed") is not True:
            raise DeviceError("confirmation")
        service.check_start(operation, params, grant=self.grant)
        if not service.capabilities()["is_mock"]:
            if self.confirm is None or not self.confirm(operation, params):
                raise DeviceError("confirmation")
        self.pending = service.start(operation, params, grant=self.grant)


@contextmanager
def mock_robot(driver=None):
    """Run a self-contained simulated device without a project, GUI or serial port."""
    from .service import HardwareService
    if driver is not None and driver.capabilities().get("is_mock") is not True:
        raise DeviceError("permission")
    service = HardwareService(driver)
    try:
        service.connect().result(timeout=3)
        service.enable(True)
        endpoint = RobotEndpoint(service, service.claim_script())
        yield Robot(endpoint.request)
    finally:
        service.close()
