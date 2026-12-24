"""Responsive analysis panel. Plotting, summaries and SVG export also work without Qt."""
from html import escape
from pathlib import Path
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from PySide6.QtSvg import QSvgRenderer

from .interface_resources import theme
from .experiments.analysis import by_algorithm, summarize
from .experiments.plots import KINDS, HEIGHT, WIDTH, chart, fmt, label, parameter_names


class ChartView(W.QWidget):
    zoomed = C.Signal(float)

    def __init__(self, area):
        super().__init__()
        self.area = area
        self.renderer = QSvgRenderer(self)
        self.setMouseTracking(True)
        self.factor = 1.
        self.drag = self.plot = None

    def show_plot(self, plot):
        self.plot = plot
        self.renderer.load(C.QByteArray(plot.svg().encode("utf8")))
        self.fit()
        self.update()

    def fit(self):
        viewport = self.area.viewport()
        width = max(380, min(viewport.width(), viewport.height()*WIDTH/HEIGHT))
        self.resize(int(width*self.factor), int(width*self.factor*HEIGHT/WIDTH))

    def paintEvent(self, event):
        with G.QPainter(self) as painter:
            self.renderer.render(painter, C.QRectF(self.rect()))

    def mousePressEvent(self, event):
        self.drag = event.globalPosition()
        self.setCursor(C.Qt.ClosedHandCursor)

    def mouseReleaseEvent(self, event):
        self.drag = None
        self.unsetCursor()

    def hit(self, point):
        if self.plot is not None:
            x = point.x()*WIDTH/self.width()
            y = point.y()*HEIGHT/self.height()
            for left, top, w, h, tip in reversed(self.plot.hits):
                if left <= x <= left+w and top <= y <= top+h:
                    return tip
        return ""

    def mouseMoveEvent(self, event):
        if self.drag is not None:
            delta = self.drag-event.globalPosition()
            self.drag = event.globalPosition()
            for d, bar in ((delta.x(), self.area.horizontalScrollBar()),
                           (delta.y(), self.area.verticalScrollBar())):
                bar.setValue(bar.value()+round(d))
        else:
            tip = self.hit(event.position())
            if tip:
                W.QToolTip.showText(event.globalPosition().toPoint(), escape(tip), self)
            else:
                W.QToolTip.hideText()

    def wheelEvent(self, event):
        if event.angleDelta().y():
            self.zoomed.emit(1.2 if event.angleDelta().y() > 0 else 1/1.2)
        event.accept()


class ExperimentCharts(W.QWidget):
    """Filters operate on the selected view only. The caller retains all original rows."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.language, self.theme_name = "zh", "light"
        self.rows, self.compare = [], None
        self.summary = {}
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(1, 1, 1, 1)
        primary, secondary = W.QHBoxLayout(), W.QHBoxLayout()
        layout.addLayout(primary)
        layout.addLayout(secondary)
        for key in ("kind", "metric_box", "algorithm", "status", "axis", "param_a", "param_b"):
            box = W.QComboBox(objectName="experiment_"+key)
            box.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
            box.setMinimumContentsLength(4)
            box.currentIndexChanged.connect(self.refresh)
            setattr(self, key, box)
            (secondary if key in ("axis", "param_a", "param_b") else primary).addWidget(box, 1)
        self.outcomes = W.QCheckBox()
        self.outcomes.toggled.connect(self.refresh)
        secondary.addWidget(self.outcomes)
        self.minus, self.reset, self.plus, self.save = [W.QPushButton(t) for t in ("−", "100%", "+", "SVG")]
        for item in (self.minus, self.reset, self.plus, self.save):
            item.setAutoDefault(False)
            secondary.addWidget(item)
        self.minus.clicked.connect(lambda: self.zoom(1/1.2))
        self.plus.clicked.connect(lambda: self.zoom(1.2))
        self.reset.clicked.connect(lambda: self.zoom(0))
        self.save.clicked.connect(self.export_svg)
        self.area = W.QScrollArea()
        self.canvas = ChartView(self.area)
        self.canvas.zoomed.connect(self.zoom)
        self.area.setWidget(self.canvas)
        self.area.setAlignment(C.Qt.AlignCenter)
        self.area.viewport().installEventFilter(self)
        self.area.setMinimumHeight(150)
        self.info = W.QLabel()
        self.info.setWordWrap(True)
        self.info.setTextFormat(C.Qt.PlainText)
        layout.addWidget(self.info)
        split = W.QSplitter(C.Qt.Vertical)
        split.addWidget(self.area)
        self.table = W.QTableWidget()
        self.table.setEditTriggers(W.QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.setAlternatingRowColors(True)
        self.table.setMinimumHeight(70)
        split.addWidget(self.table)
        split.setSizes([330, 140])
        layout.addWidget(split, 1)
        self.set_language("zh")
        self.set_theme("light")

    def eventFilter(self, obj, event):
        if event.type() == C.QEvent.Resize and obj == self.area.viewport():
            self.canvas.fit()
        return super().eventFilter(obj, event)

    def tr_label(self, key):
        return label(key, self.language)

    def set_theme(self, name):
        self.theme_name = name
        colors = theme(name)
        self.area.setStyleSheet(f'QScrollArea {{background-color: {colors["surface"]}; border: 0;}}')
        self.table.setStyleSheet(f'QTableWidget {{background: {colors["surface"]}; '
                                 f'alternate-background-color: {colors["background"]}; '
                                 f'gridline-color: {colors["border"]}; color: {colors["foreground"]};}}')
        self.refresh()

    def set_language(self, code):
        self.language = code
        self._options(self.kind, KINDS, self.tr_label, "bar")
        self._options(self.status, ("all", "success", "bad"), self.tr_label)
        self.outcomes.setText(self.tr_label("success")+" / "+self.tr_label("bad"))
        self.save.setText(self.tr_label("save"))
        self.algorithm.setToolTip(self.tr_label("filter"))
        self.metric_box.setToolTip(self.tr_label("metric"))
        self._refill()

    def _options(self, box, keys, caption, default=None):
        current = box.currentData() if box.count() else default
        with C.QSignalBlocker(box):
            box.clear()
            for key in keys:
                box.addItem(caption(key), key)
            if box.count():
                box.setCurrentIndex(max(0, box.findData(current)))

    def set_rows(self, rows, compare=None):
        rows = list(rows)
        self.set_data(rows, summarize(rows), compare=compare)

    def set_data(self, rows, summary, *, compare=None):
        self.rows, self.compare, self.summary = rows, list(compare) if compare is not None else None, summary
        self._refill()

    def _refill(self):
        metrics = tuple(self.summary.get("metrics", {}))
        names = sorted({r["algorithm"] for r in self.rows} | {r["algorithm"] for r in self.compare or []})
        axes = parameter_names(self.rows)
        self._options(self.metric_box, ("success_rate", *metrics), self.tr_label)
        self._options(self.axis, ("completion", *metrics), lambda name: "X · "+self.tr_label(name))
        self._options(self.algorithm, (None, *names), lambda name: name or self.tr_label("all"))
        self._options(self.param_a, axes, lambda name: "X · "+name)
        self._options(self.param_b, (None, *axes), lambda name: "Y · "+(name or self.tr_label("algorithm")),
                      axes[1] if len(axes)>1 else None)
        self.refresh()

    def _selected(self, rows):
        name, state = self.algorithm.currentData(), self.status.currentData()
        return [r for r in rows if (name is None or name == r["algorithm"])
                and (state == "all" or (state == "success") == r["success"])]

    def refresh(self, *_):
        kind = self.kind.currentData()
        metric = self.metric_box.currentData()
        self.param_a.setVisible(kind == "heat")
        self.param_b.setVisible(kind == "heat")
        self.axis.setVisible(kind in ("line", "scatter"))
        self.outcomes.setVisible(kind == "scatter")
        self.metric_box.setEnabled(kind != "reasons")
        selected = self._selected(self.rows)
        other = self._selected(self.compare) if self.compare is not None else None
        a, b = self.param_a.currentData(), self.param_b.currentData()
        plot = chart(selected, kind, metric, x=self.axis.currentData(), a=a, b=b if a != b else None,
                     language=self.language, style=self.theme_name, compare=other,
                     outcomes=kind=="scatter" and self.outcomes.isChecked())
        self.canvas.show_plot(plot)
        self.info.setText(f'{self.tr_label("shown")} {len(selected)}/{len(self.rows)} · {self.tr_label("zoom")}')
        self._fill_table(selected, other, metric)

    def _fill_table(self, selected, other, metric):
        columns = ("algorithm", "count", "success_rate", "mean", "median", "min", "max", "P90", "P95", "P99",
                   "σ", "init_s", "algorithm_s", "simulation_s", "wall_s")
        data = []
        for rows, tag in ((selected, "current"), (other or [], "history")):
            for name, s in by_algorithm(rows).items():
                prefix = self.tr_label(tag)+" · " if other is not None else ""
                if metric == "success_rate":
                    from .experiments.analysis import describe
                    stats = describe([int(r["success"]) for r in rows if r["algorithm"] == name])
                else:
                    stats = s["metrics"].get(metric, {})
                data.append([prefix+name, f'{stats.get("count", 0)}/{s["completed"]}', f'{s["success_rate"]:.2%}',
                             *(fmt(stats.get(k)) for k in ("mean", "median", "min", "max", "p90", "p95", "p99", "std")),
                             *(fmt(s["metrics"].get(k, {}).get("mean")) for k in columns[-4:])])
        self.table.setColumnCount(len(columns))
        self.table.setHorizontalHeaderLabels([self.tr_label(c) for c in columns])
        self.table.setRowCount(len(data))
        for i, values in enumerate(data):
            for j, value in enumerate(values):
                item = W.QTableWidgetItem(value)
                self.table.setItem(i, j, item)
        self.table.resizeColumnsToContents()
        self.table.setColumnWidth(0, min(240, self.table.columnWidth(0)+12))

    def zoom(self, multiplier):
        self.canvas.factor = min(6., max(.7, self.canvas.factor*multiplier)) if multiplier else 1.
        self.reset.setText(f"{self.canvas.factor:.0%}")
        self.canvas.fit()

    def export_svg(self):
        name, _ = W.QFileDialog.getSaveFileName(self, self.tr_label("save"), "chart.svg", "SVG (*.svg)")
        if name:
            try:
                Path(name).write_text(self.canvas.plot.svg(), encoding="utf-8")
            except OSError as exc:
                W.QMessageBox.warning(self, self.tr_label("save"), str(exc))
