"""D2F7 capture payload. Each record is 24 bytes rendered as 48 hex digits."""
from struct import Struct

_RECORD = Struct(">IIIBBhhhhh")
_MODES = ("NONE", "PROBE", "RAMP", "QUINT", "S15", "S45", "S90", "LOCK", "E5", "E15", "E45", "E90")
_PHASES = ("IDLE", "SETTLE", "HELD", "OUT", "WAIT_OUT", "BACK", "WAIT_BACK", "CENTER",
           "WAIT_CENTER", "DONE", "FAULT")
_DEG = 360 / 16384


def decode_batch(field):
    """Keep the raw word, including a negative per-channel read error, on every attempt."""
    if field == "-":
        return []
    if not field or len(field) > 18*48 or len(field) % 48 or not field.isalnum():
        raise ValueError("D2F7 采样批次长度异常")
    result = []
    for seq, micros, ticket, mode, phase, steps, a, b, delta, drift in _RECORD.iter_unpack(bytes.fromhex(field)):
        if (mode >= len(_MODES) or phase >= len(_PHASES) or not -1400 <= steps <= 2800
                or not -4 <= a < 16384 or not -4 <= b < 16384
                or any(v != 32767 and not -8192 <= v < 8192 for v in (delta, drift))):
            raise ValueError("D2F7 采样字段越界")
        result.append(dict(seq=seq, board_us=micros, ticket=f"{ticket:08x}", mode=_MODES[mode],
                           phase=_PHASES[phase], steps=steps, raw5=a, raw6=b,
                           j1=a*_DEG if a >= 0 else None, j2=b*_DEG if b >= 0 else None,
                           j1_error=min(a, 0), j2_error=min(b, 0),
                           delta=delta*_DEG if delta != 32767 else None,
                           drift=drift*_DEG if drift != 32767 else None))
    return result
