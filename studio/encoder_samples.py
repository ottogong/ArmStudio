"""Compact random-access storage for parsed, two-axis MT6701 RX frames."""
from math import isnan, nan
from operator import index as as_index
from struct import Struct

from .board_feedback import AXES, merge_duplicate


# These are decoded in-memory fields, independent of the JSONL interchange format.
# Keep the firmware angle itself: the integrity check compares it to the raw count.
_AXIS = Struct("=dhhBB")  # angle, raw, I²C status, flags, fault text index
_SIZE = _AXIS.size * len(AXES)


class EncoderSamples:
    def __init__(self, merge_same_time=False):
        self.times = []
        self._data = bytearray()
        self._faults = [""]
        self._fault_index = {"": 0}
        self.merge_same_time = merge_same_time

    def __len__(self):
        return len(self.times)

    def __getitem__(self, key):
        if isinstance(key, slice):
            return [self[i] for i in range(*key.indices(len(self)))]
        i = as_index(key)
        if i < 0:
            i += len(self)
        if not 0 <= i < len(self):
            raise IndexError("RX sample index out of range")
        stamp = self.times[i]
        encoders = {}
        for j, name in enumerate(AXES):
            angle, raw, status, flags, fault = _AXIS.unpack_from(self._data, i*_SIZE + j*_AXIS.size)
            item = dict(joint=name, unit="rad", time=stamp, value=None if isnan(angle) else angle,
                        raw=None if raw < 0 else raw, i2c_status=None if status == -2 else status,
                        saturated=(None,False,True)[flags & 3])
            if fault:
                item["fault"] = self._faults[fault]
            if flags & 4:
                item["conflict"] = True
            encoders[name+"_mt6701"] = item
        return dict(time=stamp, joints={}, encoders=encoders, contacts=None)

    def append_frame(self, stamp, encoders):
        if self.merge_same_time and self.times and stamp == self.times[-1]:
            previous = self[-1]["encoders"]
            merge_duplicate(previous, encoders)
            encoders = previous
            del self._data[-_SIZE:]
        else:
            self.times.append(stamp)
        for name in AXES:
            item = encoders[name+"_mt6701"]
            fault = item.get("fault", "")
            if fault not in self._fault_index:
                self._fault_index[fault] = len(self._faults)
                self._faults.append(fault)
            saturated = item["saturated"]
            flags = 0 if saturated is None else 1+int(saturated)
            if item.get("conflict"):
                flags |= 4
            self._data.extend(_AXIS.pack(
                nan if item["value"] is None else item["value"],
                -1 if item["raw"] is None else item["raw"],
                -2 if item["i2c_status"] is None else item["i2c_status"],
                flags, self._fault_index[fault],
            ))
