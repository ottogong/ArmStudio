"""Paginated cases, annotated replay, statistics and experiment history."""
import json
from pathlib import Path

from PySide6 import QtCore as C, QtWidgets as W

from .experiment_ui_config import row
from .experiment_ui_data import CHART_LIMIT, STATS_LIMIT, history


USER = C.Qt.ItemDataRole.UserRole
HORIZONTAL, VERTICAL = C.Qt.Horizontal, C.Qt.Vertical


def tree(name, stretch=0):
    table = W.QTreeWidget(objectName=name)
    table.setRootIsDecorated(False)
    table.setUniformRowHeights(True)
    table.setAlternatingRowColors(True)
    table.setEditTriggers(W.QAbstractItemView.NoEditTriggers)
    table.header().setStretchLastSection(False)
    table.header().setSectionResizeMode(W.QHeaderView.ResizeToContents)
    table.setProperty("stretchColumn", stretch)
    table.setMinimumHeight(95)
    return table


def headers(table, labels):
    table.setHeaderLabels(labels)
    table.header().setSectionResizeMode(table.property("stretchColumn"), W.QHeaderView.Stretch)


def value(number):
    if number is None:
        return "—"
    if isinstance(number, float):
        return f"{number:.5g}"
    return str(number)


def plain(name):
    field = W.QPlainTextEdit(readOnly=True, objectName=name)
    field.setLineWrapMode(W.QPlainTextEdit.NoWrap)
    return field


class Overview(W.QWidget):
    KEYS = ("rate", "success", "failure", "timeout_status", "exceptions", "speed", "elapsed", "eta")
    METRICS = ("count", "mean", "min", "max", "median", "std", "p90", "p95", "p99")

    def __init__(self, window):
        super().__init__()
        self.window = window
        box = W.QVBoxLayout(self)
        self.numbers = []
        cards = W.QGridLayout()
        box.addLayout(cards)
        for i, key in enumerate(self.KEYS):
            frame = W.QFrame(objectName="panel")
            col = W.QVBoxLayout(frame)
            col.setContentsMargins(10, 6, 10, 6)
            col.setSpacing(1)
            cap = window.label(key)
            cap.setObjectName("muted")
            col.addWidget(cap)
            number = W.QLabel("—", objectName="brand")
            col.addWidget(number)
            self.numbers.append(number)
            cards.addWidget(frame, i//4, i%4)
        self.table = tree("experimentStats")
        box.addWidget(self.table, 1)
        self.sample = W.QLabel(wordWrap=True)
        box.addWidget(self.sample)
        self.sample.hide()

    def refresh(self):
        tr, view, ref = self.window.t, self.window.view, self.window.reference
        self.table.clear()
        headers(self.table, [tr(k) for k in ("metric", *self.METRICS)])
        self.sample.setVisible(bool(view and max(view.stats["completed"], ref.stats["completed"] if ref else 0) > CHART_LIMIT))
        self.sample.setText(tr("sampled", charts=CHART_LIMIT, stats=STATS_LIMIT))
        if not view:
            for label in self.numbers:
                label.setText("—")
            return
        s = view.stats
        values = (f"{s['success_rate']:.1%}" if s["completed"] else "—", s["success"], s["failure"],
                  s["timeout"], s["exceptions"], f"{s['throughput']:.2f}/s", f"{s['elapsed_s']:.1f} s",
                  "—" if s["eta_s"] is None else f"{s['eta_s']:.1f} s")
        for label, number in zip(self.numbers, values):
            label.setText(str(number))
        available = set(s["metrics"]) | (set(ref.stats["metrics"]) if ref else set())
        requested = view.meta["metrics"]
        timings = ("init_s", "algorithm_s", "simulation_s", "wall_s")
        order = list(dict.fromkeys([*(requested or sorted(available.difference(timings))), *timings]))
        for name in order:
            for source in (view, ref):
                if not source or name not in source.stats["metrics"]:
                    continue
                title = tr(name) if name in timings else name
                numbers = source.stats["metrics"][name]
                if ref:
                    title = ("A · " if source is view else "B · ")+title
                item = W.QTreeWidgetItem(self.table, [title, *(value(numbers.get(key)) for key in self.METRICS)])
                item.setToolTip(0, source.meta["name"])


class Cases(W.QWidget):
    MODES = ("all", "failed", "failure", "timeout", "error", "crash", "success", "favorite", "regression")

    def __init__(self, window):
        super().__init__()
        self.window = window
        box = W.QVBoxLayout(self)
        self.mode = W.QComboBox(objectName="caseFilter")
        for key in self.MODES:
            self.mode.addItem(key, key)
        self.query = W.QLineEdit(objectName="caseQuery")
        self.query.setClearButtonEnabled(True)
        self.page = 1
        self.selected = self.key = None
        self.previous = window.button("previous", lambda: self.request(self.page-1))
        self.next = window.button("next", lambda: self.request(self.page+1))
        self.page_text = W.QLabel()
        box.addLayout(row(self.mode, self.query, self.previous, self.page_text, self.next))
        split = W.QSplitter(VERTICAL)
        box.addWidget(split, 1)
        self.table = tree("experimentCases", 4)
        split.addWidget(self.table)
        self.details = W.QSplitter(HORIZONTAL)
        self.current = plain("currentCase")
        self.before = plain("referenceCase")
        self.details.addWidget(self.current)
        self.details.addWidget(self.before)
        self.before.hide()
        split.addWidget(self.details)
        split.setSizes([205, 215])
        self.tags, self.note = W.QLineEdit(), W.QLineEdit()
        self.favorite, self.regression = W.QCheckBox(), W.QCheckBox()
        window.bind(self.favorite, "favorite")
        window.bind(self.regression, "regression")
        self.save = window.button("annotate", self.annotate)
        box.addLayout(row(window.label("tags"), self.tags, window.label("note"), self.note,
                          self.favorite, self.regression, self.save))
        self.preview = window.button("preview", self.show_preview)
        self.replay = window.button("replay", lambda: window.reproduce())
        self.fix = window.button("fix", lambda: window.reproduce(replace=True))
        self.suite = window.button("suite", lambda: window.reproduce(suite=True))
        self.suite_new = window.button("suite_new", lambda: window.reproduce(suite=True, replace=True))
        box.addLayout(row(self.preview, self.replay, self.fix, None, self.suite, self.suite_new))
        self.timer = C.QTimer(self, singleShot=True, interval=200)
        self.timer.timeout.connect(lambda: self.request(1))
        self.mode.currentIndexChanged.connect(lambda: self.request(1))
        self.query.textChanged.connect(lambda: self.timer.start())
        self.table.currentItemChanged.connect(self.select)
        self.retranslate()
        self.clear()

    def retranslate(self):
        tr = self.window.t
        self.query.setPlaceholderText(tr("query"))
        self.tags.setPlaceholderText(tr("tags_hint"))
        for i, key in enumerate(self.MODES):
            self.mode.setItemText(i, tr("timeout_status" if key == "timeout" else key))
        headers(self.table, [tr(k) for k in ("case_id", "seed", "algorithm", "status", "reason", "tags")])
        self.current.setPlaceholderText(tr("empty"))
        self.before.setPlaceholderText(tr("no_match"))
        for field, title in ((self.current, "results"), (self.before, "baseline")):
            content = field.toPlainText()
            if content:
                field.setPlainText(tr(title)+"\n"+content.partition("\n")[2])

    def clear(self):
        self.selected = self.key = None
        self.table.clear()
        self.page_text.clear()
        self.previous.setEnabled(False)
        self.next.setEnabled(False)
        self.page = 1
        self.clear_details()

    def clear_details(self):
        self.current.clear()
        self.before.clear()
        self.before.hide()
        self.tags.clear()
        self.note.clear()
        self.favorite.setChecked(False)
        self.regression.setChecked(False)
        self.selected = self.key = None
        self.buttons()

    def buttons(self):
        present = self.selected is not None
        idle = not self.window.busy
        for field in (self.tags, self.note, self.favorite, self.regression, self.save):
            field.setEnabled(present and idle)
        view = self.window.view
        inputs = (self.selected or {}).get("inputs") or {}
        scene = "scene" in inputs or ("blocks" in inputs and ("size" in inputs or "walls" in inputs))
        self.preview.setEnabled(bool(present and idle and view and (view.meta["project"] or scene)))
        for button in (self.replay, self.fix):
            button.setEnabled(present and idle and not self.window.runner)
        for button in (self.suite, self.suite_new):
            button.setEnabled(bool(idle and not self.window.runner and view and view.regression_count))

    def request(self, number=None, *, force=False):
        if self.window.index is None:
            return
        number = self.page if number is None else number
        query, mode = self.query.text(), self.mode.currentData()
        index = self.window.index
        self.window.submit("page", lambda: index.page(query, mode, number),
                           lambda page: self.populate(page, force))

    def populate(self, page, force):
        count, self.page, pages, entries = page
        tr = self.window.t
        self.previous.setEnabled(self.page > 1)
        self.next.setEnabled(self.page < pages)
        self.page_text.setText(tr("page", count=count, page=self.page, pages=pages))
        selected = None
        with C.QSignalBlocker(self.table):
            self.table.clear()
            for item, note in entries:
                tags = " · ".join(note.get("tags", []))
                status = tr("timeout_status" if item.status == "timeout" else item.status)
                title = ("★ " if note.get("favorite") else "") + item.case_id
                line = W.QTreeWidgetItem(self.table, [title, str(item.seed), item.algorithm,
                                                        status, item.reason, tags])
                line.setData(0, USER, item.key)
                line.setToolTip(0, item.key)
                line.setToolTip(4, item.reason)
                if item.key == self.key:
                    selected = line
            self.table.setCurrentItem(selected or self.table.topLevelItem(0))
        if selected is None or force or self.selected is None:
            self.select()

    def select(self):
        self.clear_details()
        item = self.table.currentItem()
        if item is not None:
            window = self.window
            key = item.data(0, USER)
            index, other = window.index, window.reference_index
            self.key = key
            window.submit("details", lambda: index.inspect(key, other),
                          lambda payload: self.show_details(key, payload))

    def show_details(self, key, payload):
        if key != self.key:
            return
        self.selected, content, old, note = payload
        tr = self.window.t
        self.before.setVisible(self.window.reference is not None)
        for field, record, title in ((self.current, content, "results"), (self.before, old, "baseline")):
            if record:
                field.setPlainText(tr(title) + "\n" + record[0] + ("\n"+tr("truncated") if record[1] else ""))
            else:
                field.clear()
        self.tags.setText(", ".join(note.get("tags", [])))
        self.note.setText(note.get("note", ""))
        self.favorite.setChecked(note.get("favorite", False))
        self.regression.setChecked(note.get("regression", False))
        self.buttons()

    def annotate(self):
        index, key = self.window.index, self.key
        values = dict(tags=self.tags.text().replace("，", ",").split(","), note=self.note.text(),
                      favorite=self.favorite.isChecked(), regression=self.regression.isChecked())

        def done(count):
            self.window.view.regression_count = count
            self.window.message(self.window.t("saved_note"))
            self.request(force=True)
            self.buttons()

        self.window.submit("annotate", lambda: index.annotate(key, values), done, exclusive=True)

    def show_preview(self):
        try:
            from .experiment_preview import show_preview
            show_preview(self.window, self.window.view.root, self.selected)
        except Exception as exc:
            self.window.error(exc)


class History(W.QWidget):
    def __init__(self, window):
        super().__init__()
        self.window = window
        self.items = []
        box = W.QVBoxLayout(self)
        self.open = window.button("open", self.open_selected)
        self.compare = window.button("compare", lambda: self.open_selected(True))
        self.import_ = window.button("import", self.choose)
        self.import_compare = window.button("import_compare", lambda: self.choose(True))
        self.refresh_button = window.button("refresh", self.refresh)
        box.addLayout(row(self.refresh_button, self.import_, self.import_compare, None, self.open, self.compare))
        self.table = tree("experimentHistory")
        self.details = plain("snapshotInfo")
        split = W.QSplitter(VERTICAL)
        split.addWidget(self.table)
        split.addWidget(self.details)
        split.setSizes([230, 170])
        box.addWidget(split, 1)
        box.addWidget(window.label("history_hint", wrap=True))
        self.table.itemDoubleClicked.connect(lambda *_: self.open_selected())
        self.table.currentItemChanged.connect(self.select)

    def buttons(self):
        idle = not self.window.busy and not self.window.runner
        can_compare = idle and bool(self.window.view)
        self.import_.setEnabled(idle)
        self.import_compare.setEnabled(can_compare)
        self.open.setEnabled(idle and bool(self.table.currentItem()))
        self.compare.setEnabled(can_compare and bool(self.table.currentItem()))

    def refresh(self):
        self.window.submit("history", history, self.fill)

    def fill(self, items):
        self.items = items
        tr = self.window.t
        self.table.clear()
        headers(self.table, [tr(k) for k in ("name", "created", "status", "count", "seed", "version")])
        for i, (_, meta) in enumerate(items):
            item = W.QTreeWidgetItem(self.table, [meta["name"], meta["created"][:19].replace("T", " ")+" UTC",
                                                      tr(meta["status"]), str(meta["total"]), str(meta["seed"]),
                                                      str(meta["version"])])
            item.setData(0, USER, i)
        self.table.setCurrentItem(self.table.topLevelItem(0))
        self.buttons()

    def select(self):
        item = self.table.currentItem()
        if item:
            _, meta = self.items[item.data(0, USER)]
            shown = {k: v for k, v in meta.items() if k != "files"}
            self.details.setPlainText(json.dumps(shown, indent=2, ensure_ascii=False))
        else:
            self.details.clear()
        self.buttons()

    def open_selected(self, compare=False):
        item = self.table.currentItem()
        if item and not self.window.busy and not self.window.runner:
            self.window.open_folder(self.items[item.data(0, USER)][0], compare)

    def choose(self, compare=False):
        path = W.QFileDialog.getExistingDirectory(self.window, self.window.t("import"))
        if path:
            self.window.open_folder(Path(path), compare)
