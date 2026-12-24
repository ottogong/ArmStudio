"""Exercise reports on fresh worker output and verify chart interaction without a display."""
from collections import Counter
import csv
from html.parser import HTMLParser
import json
from math import isclose
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
from xml.etree import ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT/"examples"/"experiments"
sys.path.insert(0, str(ROOT))
from studio import experiments as experiment
from studio.experiments.analysis import describe, paired, summarize
from studio.experiment_ui_data import chart_sample, open_experiment
from studio.experiments.plots import chart, KINDS
from studio.experiments.report import export


class Audit(HTMLParser):
    def __init__(self):
        super().__init__()
        self.charts = 0

    def handle_starttag(self, tag, attrs):
        assert tag not in ("script", "iframe", "link", "object", "img")
        assert not any(key.startswith("on") or key in ("src","href") for key,value in attrs)
        self.charts += int(tag == "svg")


def statistics():
    assert summarize([], total=3)["eta_s"] is None
    dist = describe([0, 1, 2, 3, 4])
    assert dist["median"] == 2 and dist["p90"] == 3.6 and dist["p95"] == 3.8 and dist["p99"] == 3.96
    assert isclose(dist["std"], 2**.5)
    states = ("success", "failure", "timeout", "error", "crash")
    sample = [dict(status=s, success=s=="success", reason="issue", algorithm="one", wall_s=i+1,
                   params={"q":i}, metrics={"custom":i, "wall_s":.5, "flag":False}) for i,s in enumerate(states)]
    summary = summarize(sample, total=20, elapsed_s=10)
    assert summary["metrics"]["wall_s"]["mean"] == 3 and summary["metrics"]["metric.wall_s"]["mean"] == .5
    assert summary["exceptions"] == 2 and summary["unsuccessful"] == 4 and summary["success_rate"] == .2
    assert summary["throughput"] == .5 and summary["eta_s"] == 30 and summary["reasons"]["issue"] == 4
    assert "flag" not in summary["metrics"]
    print("PASS percentiles, status counts, collisions, throughput and ETA")


def audit(path, expected):
    folder = path.parent
    parser = Audit()
    parser.feed(path.read_text(encoding="utf8"))
    parser.close()
    images = list(folder.glob("*.svg"))
    assert len(images) == parser.charts >= 5
    for file in images:
        assert ET.parse(file).getroot().tag.endswith("svg")
    with (folder/"results.csv").open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
        assert len(rows) == len(expected)
    with (folder/"results.jsonl").open(encoding="utf-8") as stream:
        assert [json.loads(line) for line in stream] == expected
    result = json.loads((folder/"summary.json").read_bytes())
    assert result["statistics"]["completed"] == len(expected)
    return result


def execute(parent, script, **kwargs):
    root = experiment.create(parent, name=script+" <script>①</script>", script=EXAMPLES/(script+".py"),
                             seed=12345, **kwargs)
    experiment.run(root)
    rows = list(experiment.results(root))
    assert len(rows) == experiment.load(root)["total"] > 0
    assert {r["status"] for r in rows} <= {"success", "failure"}, [(r["reason"],r["traceback"]) for r in rows[:1]]
    print("PASS",script,len(rows),"rows",sum(r["success"] for r in rows),"success")
    return root, rows


def examples(folder):
    script = EXAMPLES/"minimal.py"
    mini, data = execute(folder, "minimal", algorithms={"=test":script}, workers=1, count=12)
    experiment.annotate(mini, data[0]["key"], tags=["报告"], note="<script>test</script>", favorite=True)
    report = export(mini)
    assert audit(report, data)["annotations"][data[0]["key"]]["favorite"]
    with (report.parent/"results.csv").open(encoding="utf-8-sig", newline="") as stream:
        assert next(csv.DictReader(stream))["algorithm"] == "'=test"
    assert "<script>" not in report.read_text(encoding="utf8")
    assert export(mini) != report and report.is_file()

    reach, data = execute(folder, "reach", workers=1, project=ROOT/"examples/V2_J1_J2",
                          count=8, parameters={"radius":[.45,.65]})
    assert {r["success"] for r in data} == {True,False}
    for row in data:
        if row["success"]:
            assert row["metrics"]["error_mm"] <= .5 and isclose(row["simulation_s"],1.9)
    audit(export(reach), data)

    sorting, data = execute(folder, "sorting", workers=1, count=10, parameters={"clearance":[0,1]})
    assert all(len(r["inputs"]["blocks"]) == 9 for r in data)
    failure = next(r for r in data if not r["success"])
    replay = experiment.run(experiment.replay(sorting, failure, directory=folder))
    rerun = list(experiment.results(replay))
    assert rerun[0]["inputs"] == failure["inputs"] and rerun[0]["output"] == failure["output"]
    assert audit(export(replay, compare=sorting), rerun)["paired"]["matched"] == 1

    a = {"Dijkstra":EXAMPLES/"search.py", "A*":EXAMPLES/"astar.py"}
    root, data = execute(folder, "search", algorithms=a, workers=1, count=10,
                         parameters={"size":[16,24],"density":[.2,.3]})
    # Reorder algorithms: numeric keys now refer to the opposite algorithm.
    other = experiment.run(experiment.copy_config(root, folder, workers=2, algorithms=dict(reversed(a.items()))))
    previous = list(experiment.results(other))
    original = {r["key"]:r for r in data}
    for r in previous:
        assert r["inputs"] == original[r["key"]]["inputs"]
    assert all(r["metrics"]["verified"] == 1 for r in data+previous)
    for row in data:
        if row["algorithm"] == "A*":
            first = original[row["key"][:-1]+"1"]
            assert first["inputs"] == row["inputs"] and first["output"]["cost"] == row["output"]["cost"]
    result = audit(export(other, folder/"export", compare=root), previous)
    assert result["paired"]["matched"] == len(data)
    assert result["paired"]["metrics"]["cost"]["max"] == 0
    current_index, _ = open_experiment(other)
    old_index, _ = open_experiment(root)
    for row in previous:
        current, _, old, _ = current_index.inspect(row["key"], old_index)
        assert current["algorithm"] != original[row["key"]]["algorithm"]
        assert json.loads(old[0])["algorithm"] == current["algorithm"]

    # Two identical scan inputs can have distinct row results. A self-comparison must be neutral.
    original_row = data[0]
    duplicate = dict(original_row, key="duplicate", success=not original_row["success"])
    pair = [original_row, duplicate]
    self_comparison = paired(pair, pair[::-1])
    assert self_comparison["matched"] == 2
    assert self_comparison["improved"] == self_comparison["regressed"] == 0
    assert paired([dict(original_row, key="other")], pair)["unmatched"] == 1
    assert paired([dict(original_row, inputs_ready=False)], pair)["unmatched"] == 1

    # A fixed stride of two would miss alternating algorithms entirely.
    alternating = [{"algorithm": name, "key": (index,name)} for index in range(10000) for name in a]
    subset = chart_sample(alternating)
    assert Counter(r["algorithm"] for r in subset) == {"A*":5000, "Dijkstra":5000}
    assert len({r["key"] for r in subset}) == 10000 and subset == chart_sample(alternating)
    print("PASS stratified sampling, reordered GUI pairing and repeated scan disambiguation")
    assert paired([dict(data[0], inputs={})], previous)["unmatched"] == 1
    print("PASS offline HTML, SVG, CSV, JSONL, JSON, search equality, replay and paired reports")
    for kind in KINDS:
        p = chart(data, kind, "expanded", a="size", b="density", compare=previous)
        assert p.hits and ET.fromstring(p.svg()) is not None
    assert len(chart((data*130)[:10000], "line", "expanded").hits) == 600
    assert "PySide6" not in sys.modules
    return data,previous


def gui(folder, rows, previous):
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    os.environ["ARMSTUDIO_SETTINGS_DIR"] = str(folder/"settings")
    from PySide6 import QtCore as C, QtWidgets as W
    from studio.experiment_charts import ExperimentCharts
    app = W.QApplication.instance() or W.QApplication([])
    panel = ExperimentCharts()
    panel.resize(850,640)
    panel.set_rows(rows,previous)
    panel.show()
    panel.set_language("en")
    panel.set_theme("dark")
    panel.metric_box.setCurrentIndex(panel.metric_box.findData("expanded"))
    for i, kind in enumerate(KINDS):
        panel.kind.setCurrentIndex(i)
        app.processEvents()
        canvas = panel.canvas
        assert canvas.renderer.isValid() and len(canvas.plot.hits) and not panel.grab().isNull()
        x,y,w,h,_ = canvas.plot.hits[0]
        pos = C.QPointF((x+w/2)*canvas.width()/860,(y+h/2)*canvas.height()/432)
        assert canvas.hit(pos)
    panel.plus.click()
    assert panel.canvas.factor > 1
    panel.reset.click()
    panel.algorithm.setCurrentIndex(1)
    assert panel.table.rowCount() == 2
    path = folder/"custom.svg"
    with patch.object(W.QFileDialog,"getSaveFileName",return_value=(str(path),"SVG")):
        panel.save.click()
    assert ET.parse(path).getroot().tag.endswith("svg")
    panel.set_language("zh")
    panel.set_theme("light")
    panel.set_rows([])
    assert not panel.canvas.plot.hits
    panel.close()
    print("PASS Qt",app.devicePixelRatio(),"seven charts, zoom, hover, filters, bilingual themes and SVG")


if __name__ == "__main__":
    statistics()
    with TemporaryDirectory() as temp:
        dest = Path(temp)
        data,old = examples(dest)
        if "--headless" not in sys.argv:
            gui(dest,data,old)
