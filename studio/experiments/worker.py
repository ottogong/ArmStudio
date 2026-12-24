"""仅由计算子进程使用。编译模板一次，每轮复制模型和状态，绝不共享用户脚本命名空间。"""
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from functools import lru_cache
import json
import os
from pathlib import Path
import random
import shutil
import sys
from time import perf_counter
import traceback
from types import ModuleType

from .cases import Case, Finished, encoded, failure
from .storage import MiB, load, resource


def _json(value):
    """支持 NumPy 标量与数组；归一化后才交给算法，确保历史输入就是原算法读到的值。"""
    def array(item):
        if type(item).__module__.startswith("numpy") and hasattr(item, "tolist"):
            return item.tolist()
        raise TypeError(f"需要可写入 JSON 的数据，收到 {type(item).__name__}")
    return json.loads(json.dumps(value, default=array, allow_nan=False, ensure_ascii=False))


@lru_cache(maxsize=64)
def _compile(path):
    return compile(path.read_bytes(), str(path), "exec", dont_inherit=True)


def _module(path, name):
    module = ModuleType(name)
    module.__file__ = str(path)
    sys.modules[name] = module
    sys.path.insert(0, str(path.parent))
    exec(_compile(path), module.__dict__)
    return module


def _detach_local(code, original_modules):
    """仅移出本案例导入的私有模块，保留解释器及重型第三方依赖。"""
    local = {}
    for key in set(sys.modules)-original_modules:
        module = sys.modules.get(key)
        location = getattr(module, "__file__", None)
        if key in ("_case_source","_case_algorithm") or (
                isinstance(location,str) and location.startswith(str(code)+os.sep)):
            local[key] = sys.modules.pop(key, None)
    return local


@contextmanager
def _algorithm(code, original_modules, source, main, target):
    """两个版本都可能 import 同名 helper。退回原评价器时恢复原版本的导入环境。"""
    if target == main:
        yield source
        return
    previous = sys.path[:]
    local = _detach_local(code, original_modules) if main.parent != target.parent else {}
    try:
        if local:
            sys.path.remove(str(main.parent))
        yield _module(target, "_case_algorithm")
    finally:
        sys.path[:] = previous
        if local:
            _detach_local(code, original_modules)
            sys.modules.update(local)


def _seed(seed, np):
    random.seed(seed)
    if np is not None:
        np.random.seed(seed)


def _result(value):
    if type(value) is bool:
        value = {"success":value}
    result = _json(value)
    if not isinstance(result, dict) or type(result.get("success")) is not bool:
        raise ValueError("evaluate 或 run 需返回包含 success 布尔值的字典")
    success = result.pop("success")
    reason = str(result.pop("reason", "" if success else "未满足成功条件"))
    metrics = result.pop("metrics", {})
    if not isinstance(metrics, dict):
        raise ValueError("metrics 需要按指标名存放的字典")
    metrics.update(result)
    return success, reason, metrics


class Worker:
    def __init__(self, root):
        os.environ["ARMSTUDIO_EXPERIMENT_WORKER"] = "1"
        os.environ["MUJOCO_GL"] = "disable"
        sys.dont_write_bytecode = True
        self.base = Path.cwd()
        self.meta = load(root)
        self.root = Path(root).resolve()
        self.template = None
        self.warmed = set()
        try:
            import serial
        except ModuleNotFoundError:
            pass
        else:
            def offline(_):
                raise serial.SerialException("批量实验不能打开物理串口")
            serial.Serial.open = offline
        try:
            import numpy as np
        except ImportError:
            np = None
        self.np = np
        # The process manager owns and removes this private working directory.
        self.code = self.base/"code"
        self.trial = self.base/"trial"
        self.trial.mkdir()
        shutil.copytree(self.root/"scripts", self.code/"scripts")
        self.main = resource(self.code, self.meta["script"])
        self.targets = {k:resource(self.code, v) for k,v in self.meta["algorithms"].items()}
        if self.meta["project"]:
            from ..headless import open_project
            local = self.base/"model"
            shutil.copytree(resource(self.root, self.meta["project"]), local)
            self.template = open_project(local)

    def close(self):
        if self.template is not None:
            self.template.close()
        _compile.cache_clear()

    def execute(self, job, prepared):
        algorithm = job["algorithm"]
        if algorithm not in self.warmed:
            self.warmed.add(algorithm)
            for _ in range(self.meta["warmup"]):
                self._one(job, lambda _:None)
        return self._one(job, prepared)

    def _one(self, job, prepared):
        begin = perf_counter()
        path = sys.path[:]
        original_modules = set(sys.modules)
        original_env = os.environ.copy()
        inputs, initial = None, None
        case = Case(deepcopy(job))
        row = failure(job, "error", "", 0.)
        try:
            # Reuse the empty folder only. Files written relative to cwd must
            # never affect a later case or an algorithm following a warm-up.
            if self.trial.is_symlink() or self.trial.is_junction():
                raise ValueError("实验临时目录不可替换为链接")
            if next(self.trial.iterdir(), None) is not None:
                shutil.rmtree(self.trial)
                self.trial.mkdir()
            os.chdir(self.trial)
            _seed(case.seed, self.np)
            main = self.main
            target = self.targets[case.algorithm]
            source = _module(main, "_case_source")
            # 在独立流生成输入，不能按算法名、重复序号或调度顺序生成不同的场景。
            if job["inputs"] is None:
                if hasattr(source, "generate"):
                    generator = Case(dict(job, repeat=1, algorithm="", params=deepcopy(job["params"])))
                    generated = source.generate(generator)
                    inputs = _json(generator.inputs if generated is None else generated)
                else:
                    inputs = {}
            else:
                inputs = deepcopy(job["inputs"])
            if not isinstance(inputs, dict):
                raise ValueError("generate(case) 需要返回可写入 JSON 的字典")
            if len(encoded(inputs)) > 4*MiB:
                raise ValueError("案例输入超过 4 MiB")
            prepared(inputs)
            row["inputs_ready"] = True
            case.inputs = deepcopy(inputs)
            _seed(case.seed, self.np)
            with self.template.fork() if self.template is not None else nullcontext() as arm:
                if arm is not None and "reset" in inputs:
                    arm.reset(**inputs["reset"])
                if hasattr(source, "setup"):
                    source.setup(arm, case)
                if arm is not None:
                    # Capture actual qpos after setup. Unchanged resets are already in the input.
                    if hasattr(source, "setup"):
                        initial = arm.engine.data.qpos.tolist()
                    start_time = arm.clock
                try:
                    with _algorithm(self.code, original_modules, source, main, target) as algorithm:
                        _seed(case.seed, self.np)
                        started = perf_counter()
                        row["init_s"] = started - begin
                        try:
                            case.output = algorithm.run(arm, case)
                        finally:
                            row["algorithm_s"] = perf_counter()-started
                        row["output"] = _json(case.output)
                        own = hasattr(algorithm, "evaluate")
                        if own:
                            result = algorithm.evaluate(arm, case)
                    if not own:
                        result = source.evaluate(arm, case) if hasattr(source, "evaluate") else case.output
                except Finished as stop:
                    result = stop.args[0]
                finally:
                    row["simulation_s"] = max(0., arm.clock-start_time) if arm is not None else 0.
                ok, reason, metrics = _result(result)
                row.update(status="success" if ok else "failure", success=ok, reason=reason[:4096],
                           metrics=metrics)
        except BaseException as exc:
            row.update(status="error", success=False, reason=f"{type(exc).__name__}: {exc}"[:4096],
                       traceback=traceback.format_exc()[-32000:])
        finally:
            os.chdir(self.base)
            sys.path[:] = path
            # Discard local helper modules including mutable globals between cases.
            _detach_local(self.code, original_modules)
            if os.environ != original_env:
                for key in os.environ.keys()-original_env.keys():
                    del os.environ[key]
                os.environ.update({k:v for k,v in original_env.items() if os.environ.get(k)!=v})
        row.update(inputs=inputs if isinstance(inputs,dict) else {}, log=case._log,
                   trajectory=case._trajectory if not row["success"] or self.meta["save_success"] else [],
                   wall_s=perf_counter()-begin)
        if initial is not None:
            row["initial_qpos"] = initial
        if len(encoded(row)) >= 8*MiB:
            return failure(dict(job, inputs=inputs), "error", "记录超过 8 MiB，减少轨迹样本", row["wall_s"])
        return row
