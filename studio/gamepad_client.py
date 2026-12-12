"""Pure-Python local pad client. Printing feedback is the default; --jog adds demo input."""
import argparse
from math import isfinite
from pathlib import Path
from time import monotonic, sleep

if __package__:
    from .gamepad_exchange import Publisher, snapshot_time_ns
    from .gamepad_trace import RECEIVERS, read_feedback
else:
    from gamepad_exchange import Publisher, snapshot_time_ns
    from gamepad_trace import RECEIVERS, read_feedback


def publish_available(writer, axes, enable):
    """跳过被 Windows 文件占用挡住的采样；下一轮必须读取当时的输入。"""
    try:
        writer.publish(axes, enable)
    except PermissionError:
        return False
    return True


def main():
    parser = argparse.ArgumentParser(description="读取日常沙盒回送；可同时发布小幅示范点动，模拟运行")
    parser.add_argument("path",type=Path,help="两端共用的手柄输入 JSON")
    parser.add_argument("--receiver",choices=RECEIVERS,action="append",help="默认显示两个接收端")
    parser.add_argument("--seconds",type=float,default=20)
    parser.add_argument("--jog",action="store_true",help="每 4 秒发布一段小幅 LX/LY 输入，其余时间回中")
    args = parser.parse_args()
    if not isfinite(args.seconds) or args.seconds<=0:
        parser.error("--seconds 必须为有限正数")
    writer = Publisher(args.path) if args.jog else None
    available = True
    start = monotonic()
    next_display = start
    try:
        while (elapsed:=monotonic()-start)<args.seconds:
            active = 1.5 <= elapsed%4. < 2.2 and args.seconds-elapsed>.25
            if writer:
                sent = publish_available(writer, {"LX":.35,"LY":-.3} if active else {}, active)
                if available!=sent:
                    print("已恢复发布当前输入" if sent else "手柄文件暂不可写，本帧已跳过。请检查占用和写权限。",flush=True)
                available = sent
            if monotonic()>=next_display:
                next_display = monotonic()+.4
                for receiver in args.receiver or RECEIVERS:
                    try:
                        row = read_feedback(args.path,receiver)
                        src = row["source"]
                        frame = (f'{src["session"]}/{src["seq"]} · 输入使能 {src["enable"]} · '
                                 f'{(snapshot_time_ns()-src["mono_ns"])/1e6:.0f} ms 前' if src else "尚未接收控制帧")
                        joints = "  ".join(f"{n}={v[0]:+.4f}/{v[1]:+.4f} {row['units'][n]}" for n,v in row["joints"].items())
                        print(f"{receiver} {row['phase']} 接管={row['enabled']} 使能生效={row['engaged']} "
                              f"{frame}　目标/反馈 {joints}",flush=True)
                    except ValueError as exc:
                        print(str(exc),flush=True)
            sleep(.025)
    except KeyboardInterrupt:
        pass
    finally:
        if writer and not publish_available(writer, {}, False):
            print("结束时文件不可写，接收端将按输入心跳超时保持。",flush=True)


if __name__=="__main__":
    main()
