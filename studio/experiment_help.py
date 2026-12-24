"""F1 与自动补全共用示例。导入时不启动任何实验。"""
import re

member = re.compile(r"(?<![\w.])(?P<kind>experiment|case)\s*\.\s*(?P<stem>[a-zA-Z_]\w*)?\Z")

API = {
    "case":{
        "id":("", "批量实验的案例编号，同一输入跨算法保持一致。"),
        "seed":("", "本轮 32 位随机种子。用 numpy.random.default_rng(case.seed) 创建独立生成器。"),
        "inputs":("", "generate(case) 返回的实际输入。重放读取已保存的数据。"),
        "params":("", "本轮扫描参数，如 case.params.get('threshold', 0.5)。"),
        "algorithm":("", "当前算法名称。"),
        "repeat":("", "第几次重复，从 1 开始。"),
        "output":("", "run(arm, case) 的返回值，evaluate 可读取。"),
        "log":("(value)", "记录一条可写入 JSON 的诊断数据。"),
        "record":("(value)", "记录轨迹点。成功案例默认不保存轨迹。"),
        "finish":("(success, reason='', **metrics)", "在 run 内按用户条件提前终止，返回结果。"),
    },
    "experiment":{
        "create":("(directory=None, *, script, ...)", "保存实验配置和脚本、工程快照，暂不执行。"),
        "run":("(root=None, **options)", "批量实验，同步运行本地可信脚本，返回结果目录。"),
        "start":("(root)", "开始或续跑，返回可 pause、resume、cancel、join 的任务。"),
        "load":("(root)", "读取实验元数据、配置与状态。"),
        "results":("(root)", "按写入顺序逐条读取实验结果。"),
        "replay":("(root, row, *, script=None)", "复现失败案例，返回保留原输入的新实验目录。"),
        "regression":("(root, *, script=None)", "将标记的历史案例组成独立回归实验。"),
        "annotate":("(root, key, *, tags=(), note='', favorite=False, regression=False)", "添加标签、备注、收藏与回归标记。"),
        "copy_config":("(root, **changes)", "复制配置，允许修改参数，不改原实验。"),
        "history":("(directory=None)", "按创建时间倒序列出实验。"),
        "workload":("(*, count, algorithms=None, parameters=None, repeats=1)", "计算案例、参数组合、重复和算法的乘积。"),
        "recommend_workers":("()", "推荐保留桌面资源的工作进程数。"),
        "default_directory":("()", "默认实验库位置。每次创建都使用其中的独立子目录。"),
        "verify":("(root)", "核对工程与脚本快照，返回配置。快照有变时报告错误。"),
        "annotations":("(root)", "读取按任务键保存的标签、收藏和回归集标记。"),
        "preview":("(root, row)", "为含三维数据的案例创建独立仿真会话，使用后关闭。"),
        "summary":("(root)", "汇总已写完的全部结果。用 success_rate 查看成功率。"),
        "export":("(root, directory=None, *, compare=None)", "导出离线 HTML 报告，返回网页路径。可指定历史实验目录 compare。"),
    },
}

TEMPLATE = '''# 保存为 .py，在“工具 → 批量实验”中选择这个文件，使用纯算法模式。
import random

def generate(case):
    return {"value": random.random()}

def setup(arm, case):
    case.log(case.seed)

def run(arm, case):
    score = case.inputs["value"]
    case.record(score)
    if score == 0:
        case.finish(False, "零值")
    return score

def evaluate(arm, case):
    ok = case.output >= case.params.get("threshold", 0.5)
    return {"success": ok, "score": case.output, "reason": "" if ok else "低于阈值"}
'''


def snippet(group,key):
    if group=="case":
        return TEMPLATE
    base = '''from studio import experiments as experiment
'''
    if key in ("history", "workload", "recommend_workers", "default_directory"):
        args = "count=10, parameters={'step':[1,2,3]}" if key=="workload" else ""
        return base + f"print(experiment.{key}({args}))\n"
    base += '''from pathlib import Path
import studio

example = Path(studio.__file__).resolve().parents[1] / "examples/experiments/minimal.py"
root = experiment.create(script=example, count=10, seed=12345, workers=2)
'''
    if key=="preview":
        base = base.replace("minimal.py", "sorting.py")
    if key=="create":
        return base+"print(root)\n"
    if key=="start":
        return base+"task = experiment.start(root)\ntask.join()\nprint(task.status, task.error)\n"
    if key=="copy_config":
        return base+"print(experiment.copy_config(root, count=5))\n"
    base += "experiment.run(root)\nrow = next(experiment.results(root))\n"
    if key in ("annotate","annotations","regression"):
        base += 'experiment.annotate(root, row["key"], note="复查", regression=True)\n'
    if key in ("annotations","verify","summary","export"):
        return base + f"print(experiment.{key}(root))\n"
    if key=="preview":
        return base + "scene = experiment.preview(root, row)\ntry:\n    print(scene.clock)\nfinally:\n    scene.close()\n"
    return base + {"load":"print(experiment.load(root))\n", "regression":"print(experiment.regression(root))\n",
                   "replay":"print(experiment.replay(root, row))\n"}.get(key, "print(root, row)\n")
