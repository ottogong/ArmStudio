"""Self-contained offline comparison and full-resolution, time-aligned exports."""
import csv
from html import escape
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from .config import FIELDS, validate

NAMES = {"kinematic":"理想运动学", "dynamic":"理想动力学", "nonideal":"非理想传动"}
COLORS = ("#788398", "#2777ad", "#d05230", "#198569", "#8b62a6")
SOURCES = {"theory":"理论", "estimate":"估算", "measured":"实测"}
STYLE = """
*{box-sizing:border-box}body{font:15px/1.6 system-ui,sans-serif;color:#192f42;background:#f1f5f7;margin:0}
main{max-width:1024px;margin:auto;padding:22px}h1{font-size:29px;line-height:1.25;margin:8px 0}
h2{font-size:19px;margin:0 0 14px}header{padding:16px 0}small{color:#186b5f;letter-spacing:2px}
section,details{background:white;border:1px solid #dce3ea;padding:18px;margin:16px 0;border-radius:10px;overflow:auto}
summary{cursor:pointer;font-weight:650}table{width:100%;border-collapse:collapse;white-space:nowrap}
th,td{border-bottom:1px solid #e4e9ee;padding:8px 11px;text-align:right;font-variant-numeric:tabular-nums}
th{font-weight:500;color:#556575}th:first-child,td:first-child{text-align:left}
p{color:#51657a;overflow-wrap:anywhere}svg{width:100%;min-width:540px;display:block}
.legend{display:flex;gap:16px;flex-wrap:wrap;font-size:14px}b{font-weight:600}
@media(max-width:580px){main{padding:10px}section{padding:12px}h1{font-size:23px}}
"""


def fmt(x):
    return "—" if x is None else f"{x:.6g}"


def _table(head, rows):
    data = ["<table><thead><tr>", *[f"<th>{escape(str(k))}</th>" for k in head], "</tr></thead><tbody>"]
    for row in rows:
        data.append("<tr>" + "".join(f"<td>{escape(str(v))}</td>" for v in row) + "</tr>")
    return "".join(data) + "</tbody></table>"


def extrema(values):
    """Preserve both extrema in each horizontal bucket."""
    if len(values) <= 1600:
        return range(len(values))
    stride = (len(values)+799)//800
    indices = {0, len(values)-1}
    for i in range(0,len(values),stride):
        span = range(i,min(i+stride,len(values)))
        indices.add(min(span,key=values.__getitem__))
        indices.add(max(span,key=values.__getitem__))
    return sorted(indices)


def _plot(title, xlabel, series):
    series = [(label, x,y,c) for label,x,y,c in series if len(x) and len(y)]
    if not series:
        return f"<section><h2>{title}</h2>保持段样本不足</section>"
    left, right = min(x[0] for _,x,_,_ in series), max(x[-1] for _,x,_,_ in series)
    bottom, top = min(min(y) for _,_,y,_ in series), max(max(y) for _,_,y,_ in series)
    margin = max(1e-10, (top-bottom)*.08)
    bottom, top = bottom-margin, top+margin
    html = [f"<section><h2>{title}</h2><div class=legend>"]
    for name,_,_,color in series:
        html.append(f'<b style="color:{color}">━ {name}</b>')
    html.append('</div><svg viewBox="0 0 900 292" xmlns="http://www.w3.org/2000/svg" '
                'fill="#4f6272" font-size="13" text-anchor="middle">')
    for i in range(6):
        y = 235-42*i
        html.append(f'<path d="M95 {y} H872" stroke="#dce3e9"/><text x="85" y="{y+4}" '
                    f'text-anchor="end">{bottom+(top-bottom)*i/5:.4g}</text>'
                    f'<text x="{95+777*i/5}" y="258">{left+(right-left)*i/5:.4g}</text>')
    for label, xs, ys, color in series:
        points = " ".join(f"{95+777*(xs[i]-left)/max(1e-12,right-left):.2f},"
                          f"{235-210*(ys[i]-bottom)/(top-bottom):.2f}" for i in extrema(ys))
        dash = ' stroke-dasharray="6 4"' if label == "原输入" else ""
        html.append(f'<polyline points="{points}" stroke="{color}" fill="none" stroke-width="1.9"{dash}/>')
    return "".join(html)+f'<text x="480" y="284">{xlabel}</text></svg></section>'


def html(result):
    model, ref, modes, cfg = (result[k] for k in ("model","reference","modes","config"))
    unit = "rad" if cfg["kind"]=="hinge" else "m"
    force = "N·m" if cfg["kind"]=="hinge" else "N"
    t = ref["t"]
    title = escape(cfg["axis"]) + " · 传动与控制对照"
    parts = [f'<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>{title}</title>'
             f'<meta name="viewport" content="width=device-width,initial-scale=1"><style>{STYLE}</style>'
             f'<main><header><small>ARMSTUDIO {escape(result["version"])}　/　离线实验</small><h1>{title}</h1>'
             f'{escape(str(model["name"]))}　·　{cfg["profile"]}　·　{cfg["shaper"]}　·　'
             f'步长 {1000*model["dt"]:g} ms　·　{len(t)-1} 步　·　种子 {cfg["seed"]}</header>']
    metrics = ["rmse","peak_error","final_error","vibration_rms","peak_effort","settling_s"]
    rows = []
    for key, data in modes.items():
        values = data["metrics"]
        rows.append([NAMES[key]]+[fmt(values[k]) if k!="settling_s" or values[k]>=0 else "未稳定"
                                  for k in metrics])
    parts.append(f'<section><h2>负载响应 · {unit}</h2>'+_table(
        ["模式","均方根误差","峰值误差","末点误差","残振 RMS",f"峰值驱动 ({force})","稳定耗时 (s)"], rows)
        +'<p>误差相对整形后的参考。残振取运动结束后去均值的均方根，保持段不足时请延长采样。'
         '理想运动学只提供轨迹基准，零力矩不代表实际驱动需求。</p></section>')
    def series(name):
        return [(NAMES[k],t,v["trace"][name],COLORS[list(NAMES).index(k)]) for k,v in modes.items()]
    parts.append(_plot(f"位置 ({unit})", "时间 (s)", [("原输入",t,ref["raw"],COLORS[4]),
                      ("整形目标",t,ref["target"],COLORS[3])] + series("position")))
    parts.append(_plot(f"位置误差 ({unit})", "时间 (s)",
                       [(k,x,[p-r for p,r in zip(y,ref["target"])],c) for k,x,y,c in series("position")]))
    parts.append(_plot(f"驱动输出 ({force})", "时间 (s)", series("effort")))
    parts.append(_plot(f"运动结束后的振动频谱 ({unit})", "频率 (Hz)",
                       [(k,m["spectrum"]["hz"],m["spectrum"]["amplitude"],c)
                        for (k,_,_,c),m in zip(series("position"),modes.values())]))
    rows = []
    for k,v in modes.items():
        fit = v["identification"]
        rows.append([NAMES[k],fmt(v["spectrum"]["peak_hz"]),fmt(fit.get("frequency_hz")),
                     fmt(fit.get("damping_ratio")),fmt(fit.get("r2")),fit["reason"]])
    parts.append('<section><h2>等效单模态辨识</h2>'+_table(
        ["模式","谱峰 Hz","固有频率 Hz","阻尼比","R²","判定"],rows)
        +'<p>仅适用于近似单模态的自由衰减。闭环和摩擦会改变辨识结果。频谱峰值不能直接当作固有频率。</p></section>')
    parts.append('<details><summary>参数、单位与来源</summary>'+_table(
        ["字段","数值","单位","来源"], [[k, fmt(cfg[k]), FIELDS[k][2 if unit=="rad" else 3],
                               SOURCES[cfg["sources"][k]]] for k in FIELDS])
        +f'<p>{escape(cfg["note"])}</p><p>MuJoCo {escape(model["mujoco"])} · 模型摘要 {model["sha256"]}</p></details>'
         '<p>图形保留分段极值，完整波形见 traces.csv。示例参数仅用于计算，未经实机验证。'
         '请核对来源、信号定义和单位后再作比较。</p></main></html>')
    return "".join(parts)


def export(folder: Path, result):
    from . import save_config
    validate(result["config"])
    folder.mkdir(parents=True, exist_ok=True)
    destination = folder/("drive-"+uuid4().hex[:12])
    with TemporaryDirectory(dir=folder) as tmp:
        stage = Path(tmp)/"report"
        stage.mkdir()
        save_config(stage/"config.json", result["config"])
        (stage/"result.json").write_text(json.dumps(result, ensure_ascii=False,allow_nan=False),encoding="utf8")
        ref = result["reference"]
        columns = {k:ref[k] for k in ("t","raw","target","velocity","acceleration")}
        for mode, data in result["modes"].items():
            columns.update({mode+"_"+key:series for key,series in data["trace"].items()
                            if isinstance(series, list) and len(series)==len(ref["t"])})
        with (stage/"traces.csv").open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(columns)
            writer.writerows(zip(*columns.values(), strict=True))
        with (stage/"spectrum.csv").open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["mode","hz","amplitude"])
            for mode, data in result["modes"].items():
                s = data["spectrum"]
                writer.writerows((mode,hz,amp) for hz,amp in zip(s["hz"],s["amplitude"], strict=True))
        (stage/"report.html").write_text(html(result), encoding="utf8")
        stage.rename(destination)
    return destination
