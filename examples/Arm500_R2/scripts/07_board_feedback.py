"""在串口监视器中共享一个已连接的端口，然后按 F5 观察两秒。"""
from math import degrees
from time import monotonic, sleep

deadline = monotonic() + 2
last = None
while monotonic() < deadline:
    frame = arm.board_encoders(record=True)
    mark = (frame["connection_id"], frame["segment"], frame["seq"], frame["status"], frame["revision"])
    if mark != last:
        last = mark
        print(frame["source"], frame["port"], frame["status"], frame["reason"])
        for name, axis in frame["axes"].items():
            if axis["valid"]:
                joint = f"{degrees(axis['joint_rad']):.2f}°" if axis["joint_valid"] else axis["joint_reason"]
                print(f"{frame['board_ms']} ms · {name} · 原码 {axis['raw']} · 关节 {joint}")
            elif frame["connected"]:
                print(name, axis["reason"])
    if frame["status"] in ("unbound", "disconnected"):
        break
    sleep(.04)  # 板子采用自己的时钟，按电脑经过的实际时间轮询。
