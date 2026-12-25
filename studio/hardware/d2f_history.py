"""Offline expansion of D2F7 board captures. No serial I/O or clock alignment."""
import re

from . import d2f_model
from .d2f_protocol import DEG, ELBOW_GOALS, GOALS, stages


BOARD_CLOCK = "d2f7_board_us"
_MASK = (1 << 32) - 1


def _sample(sample):
    """Use the original word as evidence even on imported service logs."""
    seq, micros = sample["seq"], sample["board_us"]
    if (any(type(v) is not int or not 0 <= v <= _MASK for v in (seq, micros))
            or not re.fullmatch("[0-9a-f]{8}", sample["ticket"])
            or sample["mode"] not in ("LOCK", "NONE", *GOALS)
            or sample["phase"] not in ("IDLE", "HELD", "FAULT", *stages(sample["mode"]))
            or type(sample["steps"]) is not int or not -1400 <= sample["steps"] <= 2800):
        raise ValueError("D2F7 板端采样标识、时刻或步数异常")
    data = {k: sample[k] for k in ("seq", "board_us", "mode", "phase", "steps", "ticket",
                                   "raw5", "raw6", "delta", "drift")}
    moving = "j2" if data["mode"] in ELBOW_GOALS else "j1"
    for axis, key in (("j1", "raw5"), ("j2", "raw6")):
        value = data[key]
        if type(value) is not int or not -4 <= value < 16384:
            raise ValueError("D2F7 传感器原码越界")
        data[axis+"_error"] = min(value, 0)
        data[axis] = value * DEG if value >= 0 else None
        if value < 0:
            data["delta" if axis == moving else "drift"] = None
    return data


def _frame(row, header, data, owner, summary, elapsed_us, segment, gap):
    mode, phase = data["mode"], data["phase"]
    running = phase in stages(mode)[:-1]
    data.update(firmware="D2F7", age_ms=0, pins_ok=header.get("pins_ok"),
                reason="RUN" if running else phase, sign=int(mode in GOALS),
                sample_gap=gap, peak=None, unheld=None, final=None, released=None)
    # A single reply can include a prior ticket and several stages. Never
    # backfill a plateau result into samples collected before that plateau.
    if summary:
        if phase in (("CENTER", "WAIT_CENTER", "DONE") if mode == "E90"
                     else ("BACK", "WAIT_BACK", "DONE")):
            data["peak"] = summary.get("peak")
        if phase not in ("SETTLE", "IDLE", "FAULT"):
            data["unheld"] = summary.get("unheld")
        if phase == "DONE" and summary["phase"] == "DONE":
            data["final"] = summary.get("final")
            if data["seq"] == summary.get("seq"):
                data["released"] = summary.get("released")
    # host_s remains the batch receipt time. Only the expanded sample clock
    # is derived from micros(); simulated and host clocks are independent.
    result = {k: row[k] for k in ("seq", "timestamp", "host_s", "connection_id", "device_id",
                                 "port", "is_mock", "axis_units", "metadata") if k in row}
    state = {"HELD": "holding", "FAULT": "fault"}.get(phase, "connected")
    if running:
        state = "running"
    elif phase == "DONE" and summary and summary.get("holding"):
        state = "holding"
    result.update(event="sample", telemetry=data, clock=BOARD_CLOCK, board_segment=segment,
                  board_ms=elapsed_us / 1000, sample_time_s=elapsed_us / 1_000_000,
                  action="", params={}, motion_id="", aligned=False, state=state)
    if owner:
        result.update(owner)
    return result


def expand_d2f7(records):
    """Expand service sample batches once. Pass through snapshots and older logs."""
    connection = previous = None
    owners = {}
    summaries = {}
    segment = 0
    pending_gap = False
    for row in records:
        header = row.get("telemetry") or {}
        if row.get("clock") == BOARD_CLOCK and header.get("firmware") == "D2F7":
            # Recheck the raw evidence on an exported, already-expanded file.
            yield dict(row, telemetry=header | _sample(header))
            continue
        if (row.get("event") != "sample" or row.get("is_mock") is not False
                or row.get("device_id") not in (d2f_model.ID, d2f_model.ELBOW_ID)
                or header.get("firmware") != "D2F7" or "samples" not in header
                or "received_host_s" in row or "sim_s" in row or row.get("board_id")):
            yield row
            continue
        if row.get("state") not in ("connected", "holding", "running") or not row.get("connection_id"):
            yield dict(row, telemetry={k: v for k, v in header.items() if k != "samples"})
            continue
        key = row["device_id"], row["connection_id"]
        if key != connection:
            connection, previous, segment, pending_gap = key, None, 0, False
            owners.clear()
            summaries.clear()
        ticket, mode = header["ticket"], header["mode"]
        if ticket != "00000000":
            if row.get("action"):
                owners[ticket, mode] = {k: row[k] for k in ("action", "params", "motion_id") if k in row}
            # DONE may be acknowledged before a first DONE sample exists.
            # Release and preflight can deliver those samples on a later ticket.
            summaries[ticket, mode] = {k: header.get(k) for k in (
                "seq", "phase", "holding", "peak", "unheld", "final", "released")}
        pending_gap |= bool(header.get("sample_gap"))
        for sample in header["samples"]:
            data = _sample(sample)
            seq, micros = data["seq"], data["board_us"]
            if previous is None:
                elapsed_us = micros
            else:
                advance = (seq - previous[0]) & _MASK
                if not 0 < advance <= _MASK // 2:
                    continue  # overlapping batches or repeated replies
                dt = (micros - previous[1]) & _MASK
                if not 0 < dt <= _MASK // 2:
                    pending_gap = True
                    elapsed_us = micros
                else:
                    elapsed_us += dt
                if pending_gap or advance != 1:
                    segment += 1
                    pending_gap = True
            motion = data["ticket"], data["mode"]
            yield _frame(row, header, data, owners.get(motion), summaries.get(motion),
                         elapsed_us, segment, pending_gap)
            previous, pending_gap = (seq, micros), False
