"""可重复的离线实验。导入和读历史均不启动解释器、GUI 或硬件。"""
from .cases import Case, workload
from .storage import (annotate, annotations, copy_config, create, default_directory, history,
                      load, regression, replay, results, verify)


def recommend_workers():
    from .engine import recommend_workers as recommend
    return recommend()


def start(root):
    """后台运行已保存的实验，返回可暂停、继续、取消和等待的控制器。"""
    from .engine import start as launch
    return launch(root)


def run(root=None, **options):
    """同步运行实验。传已有实验目录，或用 script、count、seed 等参数新建。"""
    from .engine import run as execute
    if root is not None and options:
        raise ValueError("恢复已有实验时只传实验目录。改配置请先 copy_config")
    return execute(create(**options) if root is None else root)


def preview(root, row):
    """仅打开独立的三维会话，不执行历史脚本。使用完毕调用 close。"""
    from .initial_scene import preview as restore
    return restore(root, row)


def summary(root):
    """用完整结果计算通过率、各类失败数和指标分布。"""
    from .analysis import summarize
    meta = load(root)
    return summarize(results(root), total=meta["total"], elapsed_s=meta["elapsed_s"])


def export(root, directory=None, *, compare=None):
    """导出可离线阅读的 HTML 和配套数据，可指定历史实验作对照。"""
    from .report import export as write_report
    return write_report(root, directory, compare=compare)
