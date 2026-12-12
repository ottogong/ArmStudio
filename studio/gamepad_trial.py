"""在仿真副本的固定步界读取手柄输入带，使用桌面点动器复算运动。"""
import argparse
from contextlib import ExitStack
from dataclasses import asdict
from fractions import Fraction
import json
import os
from pathlib import Path
import signal
import sys

from .gamepad import Binding, Jog, PadState, default_bindings, driven, validate
from .gamepad_tape import AXES, read_take
from .gamepad_world import WorldMapping


def _mapping(session):
    joints = driven(session.joints())
    path = (session.project.root / "input/gamepad.json").resolve()
    if not path.is_relative_to(session.project.root.resolve()):
        raise ValueError("手柄映射路径超出工程目录")
    if not path.exists():
        return default_bindings(joints), .15, None, "desktop_defaults"
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        mode = data.get("mode", "joint")
        if mode not in ("joint", "world"):
            raise ValueError("mode 应为 joint 或 world")
        bindings = [Binding(**row) for row in data["bindings"]]
        deadzone = data["deadzone"]
        if type(deadzone) not in (int, float) or not 0 <= deadzone <= .95:
            raise ValueError("桌面死区应在 0 至 0.95 之间")
        if any(type(b.inverse) is not bool or type(b.rate) not in (int,float) for b in bindings):
            raise ValueError("关节速率或反向开关类型无效")
        if bindings or mode == "joint":
            validate(bindings, joints, deadzone)
        if mode == "world":
            jaw = "jaw" if "jaw" in joints else ""
            default = WorldMapping(jaw_joint=jaw, jaw_rate=.8 if jaw and joints[jaw]["kind"]=="hinge" else .012)
            world = WorldMapping(**data["world"]) if "world" in data else default
            world.validate(joints)
        else:
            world = None
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"请检查工程的 input/gamepad.json · {exc}") from exc
    return bindings, deadzone, world, "input/gamepad.json"


def _feedback(session):
    state = session.state()
    return dict(time_s=state["time"], tip=state["tip"],
                joints={name: dict(target=j["target"], feedback=j["value"])
                        for name, j in state["joints"].items()})


def _check_cancel(cancelled):
    if cancelled and cancelled():
        raise InterruptedError("已取消输入带试走")


def _simulate(shadow, tape, write, cancelled):
    frames = tape["frames"]
    bindings, deadzone, world, source = _mapping(shadow)
    jog = Jog(shadow)
    start = _feedback(shadow)
    jog.arm(bindings, deadzone, world=world)
    units = {n: "rad" if j["kind"]=="hinge" else "m" for n,j in shadow.joints().items()}
    world_config = {**asdict(world), "xyz":list(world.xyz)} if world else None
    header = dict(format="armstudio.gamepad-trial/v1", project=shadow.project.data["name"],
                  take_source=tape["source"], take_frames=len(frames), take_duration_ns=frames[-1][0],
                  dt_s=shadow.dt, start=start, joint_units=units, tip_position_unit="m",
                  mapping=dict(source=source, mode="world" if world else "joint", deadzone=deadzone,
                               bindings=[] if world else [asdict(b) for b in bindings],
                               world=world_config))
    if write:
        write(dict(event="header", **header))
    # Compare integer tape stamps with an exact rational grid relative to the fork.
    # Subtracting a large starting clock or accumulating binary floats can skip a boundary.
    tick_ns = Fraction(str(shadow.dt)) * 1_000_000_000
    end = -(-frames[-1][0] * tick_ns.denominator // tick_ns.numerator)
    next_index = 0
    held = None
    phase_steps = dict(neutral=0, ready=0, active=0)
    multi_edge_ticks = 0
    finished = False
    for step in range(end + 1):
        _check_cancel(cancelled)
        first = next_index
        while next_index < len(frames) and frames[next_index][0] * tick_ns.denominator <= step*tick_ns.numerator:
            next_index += 1
        multi_edge_ticks += int(next_index - first > 1)
        edges = []
        for index in range(first, next_index):
            stamp, axes, enable = frames[index]
            held = PadState(dict(zip(AXES, axes)), enable)
            jog.poll(held, edge_only=(index+1 < next_index or step == end))
            if write:
                edges.append(dict(index=index, t_ns=stamp, enable=enable, phase=jog.phase))
        if next_index == first:
            jog.poll(held)
        if step == end and jog.phase != "off":
            jog.release("输入带结束，已释放并保持")
            finished = True
        if write:
            write(dict(event="sample", step=step, input_index=next_index-1, edges=edges, enable=held.enable,
                       phase=jog.phase, reason=jog.reason, axes=jog.axes.copy(), **_feedback(shadow)))
        if jog.phase == "off":
            break
        phase_steps[jog.phase] += 1
        shadow.step()
    result = dict(**header, steps=step, input_frames_applied=next_index, multi_edge_ticks=multi_edge_ticks,
                  phase_steps=phase_steps, end_reason=jog.reason, final=_feedback(shadow),
                  outcome="end_of_tape" if finished else "jog_released")
    if write:
        write(dict(event="end", steps=step, outcome=result["outcome"], reason=jog.reason))
    return result


def run_trial(session, take, *, output=None, trace=None, cancelled=None):
    """从当前 Session 的副本开始。输入与输出相对当前目录，两个输出均为可选的新文件。"""
    from .cspace_cli import _stage_outputs
    take = Path(take).resolve()
    destinations = [Path(p).resolve() for p in (output, trace) if p is not None]
    if len(destinations) != len(set(destinations)) or take in destinations:
        raise ValueError("输入带、汇总和逐步记录需要不同的文件名")
    reserved = {(session.project.root / name).resolve() for name in ("project.json", "input/gamepad.json")}
    if reserved.intersection(destinations):
        raise ValueError("汇总和逐步记录不能写到工程清单或手柄映射的位置")
    _check_cancel(cancelled)
    tape = read_take(take)
    _check_cancel(cancelled)
    with _stage_outputs(destinations, False) as staged, ExitStack() as opened:
        shadow = opened.enter_context(session.fork())
        shadow.engine.render_enabled = False
        write = None
        if trace is not None:
            stream = opened.enter_context(staged[Path(trace).resolve()].open("w", encoding="utf-8", newline="\n"))
            def write(row):
                stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n")
        result = _simulate(shadow, tape, write, cancelled)
        if output is not None:
            staged[Path(output).resolve()].write_text(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2)
                                                       + "\n", encoding="utf-8")
        _check_cancel(cancelled)
    return result


def main(argv=None, *, default_project=None, default_take=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=default_project is None, default=default_project, type=Path,
                        help="工程目录或 project.json" + ("（默认 %(default)s）" if default_project is not None else ""))
    parser.add_argument("--take", required=default_take is None, default=default_take, type=Path,
                        help="输入带 .pad.json，以当前目录为基准" + ("（默认 %(default)s）" if default_take is not None else ""))
    parser.add_argument("--output", type=Path, help="新的汇总 JSON 文件，缺省只向标准输出写入")
    parser.add_argument("--trace", type=Path, help="新的逐物理步 JSONL 文件")
    parser.add_argument("--from-checkpoint", type=Path, help="从兼容 .armstate 起步，相对路径以工程为基准")
    parser.add_argument("--stop-file", "--cancel-file", type=Path, help="此文件出现时取消")
    args = parser.parse_args(argv)
    os.environ["ARMSTUDIO_NO_RENDER"] = "1"
    os.environ["MUJOCO_GL"] = "disable"
    from .headless import open_project
    cancelled = args.stop_file.exists if args.stop_file else None
    try:
        with ExitStack() as stack:
            if hasattr(signal, "SIGBREAK"):
                old = signal.signal(signal.SIGBREAK, signal.default_int_handler)
                stack.callback(signal.signal, signal.SIGBREAK, old)
            _check_cancel(cancelled)
            session = stack.enter_context(open_project(args.project, checkpoint=args.from_checkpoint))
            result = run_trial(session, args.take, output=args.output, trace=args.trace, cancelled=cancelled)
        print(json.dumps(result, ensure_ascii=True, allow_nan=False))
        return 0
    except (InterruptedError, KeyboardInterrupt):
        print("已取消手柄输入带试走", file=sys.stderr)
        return 130
    except (ValueError, OSError, RuntimeError, ArithmeticError) as exc:
        print(f"手柄试走未完成 · {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
