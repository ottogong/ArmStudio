"""Portable offline experiment reports. Importing data never executes a historical script."""
import csv
from datetime import datetime, timezone
from hashlib import sha256
from html import escape
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from .analysis import TIMES, by_algorithm, paired, summarize
from .plots import chart, fmt, label, parameter_names, safe
from .storage import annotations, load, results


STYLE = """
*{box-sizing:border-box}body{margin:0;color:#172739;background:#f2f5f9;
font:15px/1.65 system-ui,'Microsoft YaHei UI',sans-serif}
main{max-width:1180px;margin:auto;padding:clamp(12px,3vw,36px)}
header{border-top:5px solid #16766d;padding:21px 0 12px}
small{font-weight:600;color:#157069;letter-spacing:.06em}
h1,h2{line-height:1.28;overflow-wrap:anywhere}h1{font-size:clamp(24px,4vw,38px);margin:10px 0}
h2{font-size:19px;margin:1.6em 0 .7em}
p{color:#42576b;overflow-wrap:anywhere}
.cards,.plots{display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(148px,1fr))}
.cards div,figure,.scroll,details{background:white;border:1px solid #d9e2ed;border-radius:9px}
.cards div{padding:14px}.cards b{display:block;font-size:22px;font-variant-numeric:tabular-nums}
.plots{grid-template-columns:repeat(auto-fit,minmax(min(100%,480px),1fr))}
figure{margin:0;overflow:auto}svg{display:block;max-width:100%;height:auto}
.scroll{overflow:auto}table{border-collapse:collapse;width:100%;text-align:left;font-variant-numeric:tabular-nums}
th,td{padding:9px 13px;white-space:nowrap;border-bottom:1px solid #e7edf5}
th{background:#e4ebf5;font-weight:600}tbody tr:last-child td{border:0}
details{padding:12px;margin-top:10px}summary{cursor:pointer}
pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:13px}
@media(max-width:510px){svg{min-width:580px}.cards{grid-template-columns:1fr 1fr}}
@media print{body{background:white}figure,.cards{break-inside:avoid}.scroll{overflow:visible}td,th{white-space:normal;padding:3px;font-size:10px}}
"""


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _text(value):
    return escape(str(value))


def _cell(value):
    # Avoid treating exported algorithm names, notes and error messages as spreadsheet formulas.
    if isinstance(value, str) and (value.startswith(("\t", "\n", "\r")) or value.lstrip().startswith(("=", "+", "@", "-"))):
        return "'" + value
    return value


def _csv(path, rows):
    fields = ("key", "case_id", "algorithm", "repeat", "seed", "status", "success", "reason", *TIMES)
    params = parameter_names(rows)
    extras = sorted({name for row in rows for name in row.get("metrics", {})})
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow([*fields, *("param."+k for k in params), *("metric."+k for k in extras)])
        for row in rows:
            cells = [row.get(k) for k in fields]
            cells.extend(row["params"].get(k) for k in params)
            cells.extend(row["metrics"].get(k) for k in extras)
            writer.writerow(_cell(_json(v) if isinstance(v, (dict,list)) else v) for v in cells)


def _table(headings, records):
    head = "".join(f"<th>{_text(h)}</th>" for h in headings)
    body = []
    for record in records:
        cells = "".join(f"<td>{_text(item)}</td>" for item in record)
        body.append("<tr>"+cells+"</tr>")
    if not body:
        return "<p>没有符合条件的数据。</p>"
    return f'<div class="scroll"><table><thead><tr>{head}</tr></thead><tbody>{"".join(body)}</tbody></table></div>'


def _distribution(metrics):
    fields = ("count", "mean", "min", "max", "median", "std", "p90", "p95", "p99")
    rows = [[label(name), *(fmt(stats[key]) for key in fields)] for name,stats in metrics.items()]
    return _table(["指标", "有效数", "均值", "最小", "最大", "中位数", "标准差", "P90", "P95", "P99"], rows)


def _config(meta):
    fields = ("id", "name", "created", "version", "model", "project", "script", "algorithms",
              "algorithm_versions", "environment", "seed", "seeds", "count", "parameters", "repeats",
              "metrics", "workers", "timeout", "memory_mb", "disk_mb", "save_success", "warmup",
              "elapsed_s", "status", "total", "source_id")
    return {k:meta.get(k) for k in fields}


def _detail(title, info):
    value = json.dumps(info, ensure_ascii=False, indent=2)
    return f"<details><summary>{_text(title)}</summary><pre>{_text(value)}</pre></details>"


def _read(root, out=None, *, matching=True):
    rows = []
    for row in results(root):
        if out is not None:
            out.write(_json(row)+"\n")
        # Keep the original input in JSONL only. Compare complete canonical inputs by digest.
        inputs = row.pop("inputs", None)
        if matching and inputs is not None:
            payload = json.dumps(inputs, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
            row["inputs"] = sha256(payload.encode("utf-8")).hexdigest()
        for name in ("log", "trajectory", "output", "traceback"):
            row.pop(name, None)
        rows.append(row)
    return rows


def _summary(meta, rows):
    return dict(config=_config(meta), statistics=summarize(rows, total=meta["total"], elapsed_s=meta.get("elapsed_s",0)),
                algorithms=by_algorithm(rows))


def _algorithms(data, previous):
    lines, metrics = [], []
    for batch, name in ((data, "当前"), (previous, "历史")):
        if not batch:
            continue
        for algo, summary in batch["algorithms"].items():
            stats = summary["metrics"]
            lines.append([name, algo, summary["completed"], f'{summary["success_rate"]:.2%}',
                          *(fmt(stats.get(k,{}).get("mean")) for k in TIMES)])
            for key, fields in stats.items():
                if key not in TIMES:
                    metrics.append([name, algo, key, fields["count"], fmt(fields["mean"]),
                                    fmt(fields["median"]), fmt(fields["p95"])])
    text = _table(["实验", "算法", "次数", "成功率", *(label(k) for k in TIMES)], lines)
    if metrics:
        text += "<h2>各算法自定义指标</h2>" + _table(
            ["实验", "算法", "指标", "有效数", "均值", "中位数", "P95"], metrics)
    return text


def _html(data, rows, previous, history, folder):
    meta, stats = data["config"], data["statistics"]
    title = _text(meta["name"])
    cards = [("已完成", f'{stats["completed"]}/{stats["total"]}'), ("成功率", f'{stats["success_rate"]:.2%}'),
             ("成功", stats["success"]), ("普通失败", stats["failure"]), ("超时", stats["timeout"]),
             ("异常与崩溃", stats["exceptions"]), ("累计运行", fmt(stats["elapsed_s"])+" s"),
             ("平均吞吐量", fmt(stats["throughput"])+" /s")]
    parts = [f'<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
             f'<meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}</title>'
             f'<style>{STYLE}</style></head><body><main><header><small>ARMSTUDIO · {_text(meta["version"])}</small>'
             f'<h1>{title}</h1><p>{_text(meta["created"])} · {_text(meta["status"])} · 主种子 {_text(meta["seed"])}'
             f' · 进程 {_text(meta["workers"])}</p></header><section class="cards">']
    parts += [f"<div>{name}<b>{_text(value)}</b></div>" for name,value in cards]
    parts += ["</section>", _detail("工程、算法版本、参数与计算环境", meta), "<h2>算法对照</h2>",
              "<p>下表时间列为各自的有效样本均值。墙钟时间包含初始化和执行时间，仿真时间使用模型时钟。</p>",
              _algorithms(data, previous)]
    if previous:
        change = data["paired"]
        parts += ["<h2>历史复验</h2>", _detail("历史实验配置与环境", previous["config"]),
                  f'<p>当前结果中匹配 {change["matched"]} 条，未匹配 {change["unmatched"]} 条。'
                  f'由失败转成功 {change["improved"]} 条，由成功转失败 {change["regressed"]} 条。</p>',
                  "<p>下表为当前减历史，仅配对案例编号、种子、重复序号、参数、输入和记录的初始关节位置一致的行。"
                  "优先同名算法，历史只有一个候选时允许算法更名。不同环境、模型和预热策略会影响可比性。</p>",
                  _distribution(change["metrics"])]
    parts += ["<h2>分布与趋势</h2>", '<section class="plots">']
    metrics = stats["metrics"]
    y = next((k for k in meta.get("metrics") or () if k in metrics), "algorithm_s")
    axes = parameter_names(rows)
    figures = [("bar", "success_rate", {}), ("box", y, {}), ("line", y, {}), ("histogram", y, {})]
    if "target_x" in metrics and "target_y" in metrics:
        figures.insert(0, ("scatter", "target_y", dict(x="target_x", outcomes=True)))
    else:
        figures.append(("scatter", y, dict(x="wall_s")))
    if axes:
        figures.append(("heat", "success_rate", dict(a=axes[0], b=axes[1] if len(axes)>1 else None)))
    if stats["reasons"]:
        figures.append(("reasons", y, {}))
    for kind, metric, opts in figures:
        svg = chart(rows, kind, metric, compare=history, **opts).svg()
        (folder/(kind+".svg")).write_text(svg, encoding="utf8")
        parts.append(f"<figure>{svg}</figure>")
    parts += ["</section><p>折线和散点最多绘制 600 个样本，保留两端和纵轴极值。柱状图和箱线图至多显示 12 组，"
              "可含历史对照。其他图只使用当前实验。热力图为所选两维的合并均值，最多 14 列和 11 行。</p>",
              "<h2>当前实验统计</h2>", _distribution(metrics),
              "<h2>失败原因</h2>", _table(("原因", "次数"), list(stats["reasons"].items())[:50])]
    special = []
    notes = data["annotations"]
    for r in rows:
        note = notes.get(r["key"], {})
        if note:
            tags = list(note.get("tags", []))
            if note.get("favorite"):
                tags.append("收藏")
            if note.get("regression"):
                tags.append("回归")
            special.append([r["key"], r["algorithm"], r["seed"], r["status"], ", ".join(tags), note.get("note","")])
    parts += ["<h2>特别标记案例</h2>", _table(("记录", "算法", "种子", "状态", "标签", "备注"), special[:50]),
              "<h2>未成功案例</h2>", _table(("记录", "算法", "种子", "状态", "原因"),
                  ([r["key"], r["algorithm"], r["seed"], r["status"], safe(r["reason"], 200)]
                   for r in [row for row in rows if not row["success"]][:50])),
              "<h2>统计口径与限制</h2><p>成功率以已完成任务为分母。各指标仅使用存在的有限数值，"
              "标准差按总体计算，分位数用线性内插。原因、标记及案例各展示前 50 条。"
              "导出时只读取已写完的记录。并行顺序、系统负载和物理引擎版本可能改变耗时或数值结果。"
              "仿真和算法试验不能验证实机安全性。分享前请检查配置、日志和备注。</p></main></body></html>"]
    return "".join(parts)


def export(root, directory=None, *, compare=None):
    """Create a fresh report bundle. Only the HTML file is needed for offline viewing."""
    root = Path(root)
    meta = load(root)
    output = Path(directory) if directory is not None else root/"reports"
    output.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    dest = output/("report-"+stamp+"-"+uuid4().hex[:8])
    with TemporaryDirectory(dir=output) as temp:
        folder = Path(temp)/"report"
        folder.mkdir()
        with (folder/"results.jsonl").open("w", encoding="utf8", newline="") as stream:
            rows = _read(root, stream, matching=compare is not None)
        _csv(folder/"results.csv", rows)
        data = _summary(meta, rows)
        data["annotations"] = annotations(root)
        history = previous = None
        if compare is not None:
            history = _read(compare)
            previous = _summary(load(compare), history)
            data.update(previous=previous, paired=paired(rows, history))
        (folder/"summary.json").write_text(_json(data), encoding="utf8")
        (folder/"report.html").write_text(_html(data, rows, previous, history, folder), encoding="utf8")
        folder.rename(dest)
    return dest/"report.html"
