"""四个公开示例共用的命令行入口。运行钩子不需要导入本模块。"""
import argparse
import json
from pathlib import Path
import sys


def demo(script, title, *, project=None, algorithms=None, parameters=None):
    here = Path(script).resolve().parent
    source = here.parents[1]
    sys.path.insert(0, str(source))
    from studio import experiments as experiment
    from studio.experiments.analysis import summarize
    from studio.experiments.report import export

    parser = argparse.ArgumentParser(description=title)
    parser.add_argument("--directory", type=Path)
    parser.add_argument("--count", type=int, default=20)
    parser.add_argument("--seed", type=int, default=12345)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--parameters", type=json.loads, default=parameters)
    options = parser.parse_args()
    if algorithms:
        algorithms = {name: here / path for name, path in algorithms.items()}
    model = here.parent / project if project else None
    folder = experiment.create(options.directory, name=title, script=script, project=model,
                               algorithms=algorithms, count=options.count, seed=options.seed,
                               parameters=options.parameters, repeats=options.repeats, workers=options.workers)
    print("实验目录", folder, flush=True)
    experiment.run(folder)
    stats = summarize(experiment.results(folder))
    print("成功", stats["success"], "/", stats["completed"], f'({stats["success_rate"]:.1%})')
    print("报告", export(folder))
