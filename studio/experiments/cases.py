"""确定性案例、参数笛卡尔积和脚本可见的简单对象。仅使用标准库。"""
from decimal import Decimal
from hashlib import sha256
from itertools import product
import json
from math import prod


MAX_TOTAL = 1_000_000


def integer(name, value, low=1, high=MAX_TOTAL):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{name} ∈ [{low}, {high}]，需要整数")
    return value


def encoded(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf8")


def values(item):
    if isinstance(item, list) and item:
        encoded(item)
        return item
    if isinstance(item, dict) and set(item) == {"start", "stop", "step"}:
        if not all(type(v) in (int, float) for v in item.values()):
            raise ValueError("扫描范围必须是数值")
        encoded(item)
        a, b, step = (Decimal(str(item[k])) for k in ("start","stop","step"))
        if step and (b-a)*step >= 0:
            amount = int((b-a)/step) + 1
            integer("单个参数组合数", amount)
            if all(type(v) is int for v in item.values()):
                return range(int(a), int(a)+amount*int(step), int(step))
            return [float(a+i*step) for i in range(amount)]
    raise ValueError("参数需要非空数组或包含 start、stop 和非零 step 的同向范围")


def dimensions(parameters):
    if not isinstance(parameters, dict) or not all(isinstance(k,str) and k for k in parameters):
        raise ValueError("参数名需要非空字符串")
    return [values(item) for item in parameters.values()]


def workload(*, count, algorithms=None, parameters=None, repeats=1):
    n = algorithms if type(algorithms) is int else len(algorithms or [None])
    dims = dimensions({} if parameters is None else parameters)
    total = integer("count", count) * integer("repeats", repeats) * integer("algorithms", n)
    return integer("实验总次数", total * prod(map(len, dims)))


def case_seed(seed, index):
    # 只依赖主种子及案例序号，不使用进程随机化的 hash()。
    return int.from_bytes(sha256(f"armstudio-v1/{seed}/{index}".encode()).digest()[:4], "big")


def jobs(meta):
    if "fixed" in meta:
        yield from meta["fixed"]
        return
    parameters = meta["parameters"]
    axes = dimensions(parameters)
    for index in range(1, meta["count"]+1):
        seed = meta["seeds"].get(str(index), case_seed(meta["seed"], index))
        for scan, point in enumerate(product(*axes), 1):
            for repeat in range(1, meta["repeats"]+1):
                for number, name in enumerate(meta["algorithms"], 1):
                    yield dict(key=f"{index:05d}-{scan}-{repeat}-{number}", case_id=f"{index:05d}",
                               seed=seed, params=dict(zip(parameters, point)), repeat=repeat,
                               algorithm=name, inputs=None)


def failure(job, status, reason, wall_s, traceback=""):
    return dict(job, inputs=job.get("inputs") or {}, inputs_ready=job.get("inputs") is not None,
                status=status, reason=str(reason)[:4096],
                traceback=traceback[-32000:], output=None, metrics={}, success=False, log=[],
                trajectory=[], wall_s=wall_s, init_s=None, algorithm_s=None, simulation_s=None)


class Finished(Exception):
    """由 case.finish 提前返回本轮指标。"""


class Case:
    """用户脚本的单个案例。不同案例之间不复用可变字段。"""

    def __init__(self, job):
        self.id = job["case_id"]
        self.seed = job["seed"]
        self.repeat = job["repeat"]
        self.algorithm = job["algorithm"]
        self.params = job["params"]
        self.inputs = {}
        self.output = None
        self._log = []
        self._trajectory = []

    def log(self, value):
        """记录一条可序列化的信息。"""
        if len(self._log) < 1000:
            self._log.append(json.loads(encoded(value)))

    def record(self, value):
        """追加轨迹样本。默认只保存失败案例的轨迹。"""
        if len(self._trajectory) >= 100000:
            raise ValueError("单个案例的轨迹样本超过 100000 个")
        self._trajectory.append(json.loads(encoded(value)))

    def finish(self, success, reason="", **metrics):
        """以指定成功条件和自定义指标提前结束本次 run。"""
        raise Finished(dict(success=success, reason=reason, **metrics))
