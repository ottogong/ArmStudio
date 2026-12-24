"""Device preview providers. The UI only needs modes, fields, units and series."""
from . import cartesian, profile_xh09
from .curves import preview_axis
from .descriptions import choices, number
from .profiles import layout


class RotaryPreview:
    unit = "deg"
    delta = (-36000., 36000., 45.)
    metrics = ("angle", "speed", "acceleration", "jerk", "pulse", "interval", "xy")
    description = ("", "")
    modes = {}
    follows_position = False

    def __init__(self, device):
        self.groups, self.ranges = layout(device)

    @staticmethod
    def single(profile, name, delta):
        return preview_axis(profile, name, delta)


class BenchPreview(RotaryPreview):
    description = (profile_xh09.DESCRIPTION,
                   "D2V15. Fixed 0° / 90° pose. Return leg starts at 90° / 90°. "
                   "Links 300 / 250 mm, origin (0, −150) mm. 11200 steps per turn. Shared trajectory clock.")

    def __init__(self, device):
        super().__init__(device)
        from .curve_xh09 import PRESETS
        self.presets = PRESETS
        self.modes = {}
        for i, p in enumerate(PRESETS):
            action = "test_joint" if p.mode == "jog" else "test_"+p.mode
            mode = self.modes.setdefault(p.mode, dict(title=action, fields={}, options=[]))
            detail = f"{p.size} mm"
            if p.axis:
                detail = f"{profile_xh09.JOINTS[p.axis-1]} · {p.size} STEP · {p.period_ms:g} ms"
            if p.mode == "circle":
                detail = "R "+detail
            if p.mode == "line":
                mode["fields"]["angle"] = number(0, 359, 90, "°", digits=0)
            if p.mode in ("leg", "jog"):
                mode["fields"]["direction"] = choices(["A", "B"])
            mode["options"].append((i, detail, p.curve))

    def synchronized(self, profile, mode, index, fields, status):
        from .curve_xh09 import preview_preset
        return preview_preset(self.presets[index], **fields)


class LinearPreview:
    follows_position = True
    unit = "mm"
    delta = (-300., 300., 40.)
    metrics = ("position", "speed", "acceleration", "jerk", "xy")
    description = ("采用当前虚拟坐标。无有效反馈时从虚拟原点预演。每次动作独立读取配置。",
                   "Starts at the reported virtual position or at zero when unavailable. Each motion takes its own profile snapshot.")
    modes = {key: dict(title=key, fields=spec, options=[]) for key, spec in cartesian.ACTIONS.items()}

    def __init__(self, device):
        self.groups, self.ranges = layout(device)

    def single(self, profile, name, delta):
        if not 0 < abs(delta) <= cartesian.TRAVEL[cartesian.AXES.index(name)]:
            raise ValueError(f"|Δ{name}| ∈ (0, {cartesian.TRAVEL[cartesian.AXES.index(name)]}] mm")
        return cartesian.path(profile, (name,), [0.], [delta], 250.)

    def synchronized(self, profile, mode, index, fields, status):
        current = status.get("commanded_mm") or status.get("telemetry", {}).get("positions", {})
        start = [current.get(n, 0.) for n in cartesian.AXES]
        return cartesian.preview(profile, mode, dict(fields, confirmed=True), start)


PROVIDERS = {cartesian.ID: LinearPreview, **{name: BenchPreview for name in profile_xh09.DEVICE_IDS}}


def provider(caps):
    factory = PROVIDERS.get(caps["id"], RotaryPreview) if "presets" in caps["preview"] else RotaryPreview
    return factory(caps["id"])
