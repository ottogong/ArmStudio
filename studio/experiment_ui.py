"""Dockable batch experiment workspace. Polls futures without retaining live project state."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import monotonic, strftime

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from . import experiments
from .experiments.storage import preserves_fixed
from .experiment_charts import ExperimentCharts
from .experiment_ui_config import ExperimentConfig, row
from .experiment_ui_data import open_experiment, parse, write_report
from .experiment_ui_results import Cases, History, Overview, plain
from .experiment_ui_text import label
from .interface_resources import theme


def _stop_after_launch(future):
    if not future.cancelled() and not future.exception():
        future.result().cancel()


class ExperimentWindow(W.QDialog):
    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.language = host.property("uiLanguage") or "zh"
        self.setObjectName("experimentWindow")
        self.setSizeGripEnabled(False)
        self.resize(1020, 720)
        self.view = self.index = self.reference = self.reference_index = self.runner = None
        self.report = self.options = None
        self.copy_source = self.copy_meta = None
        self.busy = self.pausing = self.stopping = self.closed = False
        self.next_update = self.last_chart = 0.
        self.total = 0
        self.bindings = []
        self.tasks = {}
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="experiment-reader")
        self.estimate_timer = C.QTimer(self, interval=180, singleShot=True)
        self.estimate_timer.timeout.connect(self.estimate)
        box = W.QVBoxLayout(self)
        self.title = W.QLabel(objectName="heading", textFormat=C.Qt.PlainText)
        self.title.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Preferred)
        self.folder = self.button("folder", lambda: self.launch_file(self.view.root))
        self.new = self.button("new", self.new_draft)
        self.copy = self.button("copy", lambda: self.new_draft(copy=True))
        self.save = self.button("save", lambda: self.prepare(False))
        self.export = self.button("export", self.export_report)
        self.open_report = self.button("open_report", lambda: self.launch_file(self.report))
        header = row(self.title, self.new, self.copy, self.save, self.folder, self.export, self.open_report)
        header.setStretch(0, 1)
        box.addLayout(header)
        self.reference_bar = W.QWidget()
        self.reference_title = W.QLabel(textFormat=C.Qt.PlainText)
        self.reference_title.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Preferred)
        self.clear_reference = self.button("clear_compare", lambda: self.compare(None))
        self.reference_bar.setLayout(row(self.reference_title, self.clear_reference))
        self.reference_bar.layout().setStretch(0, 1)
        box.addWidget(self.reference_bar)
        self.tabs = W.QTabWidget(objectName="experimentTabs")
        box.addWidget(self.tabs, 1)
        self.config = ExperimentConfig(self)
        self.summary = Overview(self)
        self.cases = Cases(self)
        self.history = History(self)
        self.charts = ExperimentCharts(self)
        self.log = plain("experimentLog")
        self.log.setMaximumBlockCount(400)
        self.pages = dict(setup=self.config.setup, scan=self.config.scan, summary=self.summary,
                          charts=self.charts, cases=self.cases, history=self.history, log=self.log)
        for key, page in self.pages.items():
            page.setProperty("experimentPage", True)
            page.setAttribute(C.Qt.WA_StyledBackground, True)
            self.tabs.addTab(page, self.t(key))
        self.tabs.currentChanged.connect(self.on_tab)
        self.status = W.QLabel(textFormat=C.Qt.PlainText, objectName="heading")
        self.progress = W.QProgressBar(objectName="experimentProgress")
        self.progress.setMinimumWidth(105)
        self.progress.setTextVisible(False)
        self.start = self.button("start", lambda: self.prepare(True))
        self.pause = self.button("pause", self.pause_run)
        self.resume = self.button("resume", self.resume_run)
        self.stop = self.button("stop", self.cancel_run)
        box.addLayout(row(self.status, self.progress, self.start, self.pause, self.resume, self.stop))
        self.notice = W.QLabel(textFormat=C.Qt.PlainText, objectName="experimentNotice")
        self.notice.setWordWrap(True)
        self.notice.setTextInteractionFlags(C.Qt.TextSelectableByMouse)
        box.addWidget(self.notice)
        self.set_theme(host.property("uiTheme") or "light")
        self.new_draft()
        self.set_language(self.language)
        self.timer = C.QTimer(self, interval=90)
        self.timer.timeout.connect(self.tick)
        self.timer.start()

    def t(self, key, **values):
        return label(key, self.language, **values)

    def bind(self, widget, key):
        self.bindings.append((widget, key))
        widget.setText(self.t(key))

    def button(self, key, callback):
        button = W.QPushButton(autoDefault=False, objectName="experiment_"+key)
        self.bind(button, key)

        def invoke():
            try:
                callback()
            except Exception as exc:
                self.error(exc)
        button.clicked.connect(invoke)
        return button

    def label(self, key, wrap=False):
        field = W.QLabel(wordWrap=wrap, textFormat=C.Qt.PlainText)
        self.bind(field, key)
        return field

    def set_theme(self, name):
        palette = theme(name)
        self.setProperty("uiTheme", name)
        self.setStyleSheet("""
          QWidget[experimentPage="true"] {{background: {background};}}
          QTreeWidget {{alternate-background-color: {background};}}
          QHeaderView, QTableCornerButton::section {{background: {surface};}}
          QPushButton#experiment_start:enabled {{background: {primary}; color: white; font-weight: 600;}}
          QPushButton#experiment_stop:enabled {{color: {error}; font-weight: 600;}}
          QProgressBar {{background: {surface}; border: 1px solid {border}; border-radius: {radius}px; height: 12px;}}
          QProgressBar::chunk {{background: {accent};}}
          QPlainTextEdit#currentCase, QPlainTextEdit#referenceCase, QPlainTextEdit#experimentLog {{
             font-family: {editor_font}; }}
        """.format(**palette))
        self.charts.set_theme(name)

    def set_language(self, code):
        from .experiment_preview import Preview
        for dialog in self.findChildren(Preview):
            dialog.set_language(code)
        self.language = code
        self.setProperty("uiLanguage", code)
        self.setWindowTitle(self.t("title")+" · ArmStudio")
        for widget, key in self.bindings:
            widget.setText(self.t(key))
        for i, key in enumerate(self.pages):
            self.tabs.setTabText(i, self.t(key))
        self.config.retranslate()
        self.cases.retranslate()
        self.charts.set_language(code)
        self.history.fill(self.history.items)
        self.summary.refresh()
        self.display()
        self.buttons()
        if self.tabs.currentWidget() is self.cases:
            self.cases.request()
        if not self.view:
            self.schedule_estimate()

    def message(self, text):
        self.notice.setText(text[:500])
        self.notice.setToolTip(text[:4096])
        self.log.appendPlainText(strftime("%H:%M:%S  ") + text[:4096])

    def error(self, exc):
        self.message(f"{self.t('error')} · {exc}")

    def submit(self, key, task, callback, *, exclusive=False):
        # The sole reader owns the append offset and query cache. A replaced query
        # may complete, but only the newest callback can update the visible page.
        if self.closed or (exclusive and self.busy):
            return
        if key in self.tasks:
            self.tasks[key][0].cancel()
        future = self.pool.submit(task)
        self.tasks[key] = future, callback, exclusive
        if exclusive:
            self.busy = True
            self.buttons()

    def tick(self):
        for key, entry in tuple(self.tasks.items()):
            future, callback, exclusive = entry
            if not future.done() or self.tasks.get(key) is not entry:
                continue
            del self.tasks[key]
            if exclusive:
                self.busy = False
            try:
                callback(future.result())
            except Exception as exc:
                self.error(exc)
            if exclusive:
                self.buttons()
        if self.busy:
            return
        if not self.runner:
            if (self.view and self.view.meta["status"] in ("running", "paused") and
                    monotonic() >= self.next_update and "refresh" not in self.tasks):
                self.next_update = monotonic()+1
                self.submit("refresh", self.index.refresh, self.update_view)
            return
        if not self.runner.is_alive():
            error = self.runner.error
            self.runner = None
            self.pausing = self.stopping = False
            self.submit("refresh", self.index.refresh, lambda data: self.finished(data, error), exclusive=True)
        elif monotonic() >= self.next_update and "refresh" not in self.tasks:
            self.next_update = monotonic()+.75
            self.submit("refresh", self.index.refresh, self.update_view)
            self.display()
            self.buttons()

    def buttons(self):
        active = bool(self.runner)
        idle = not active and not self.busy
        draft = self.view is None
        self.new.setEnabled(idle)
        self.copy.setEnabled(idle and not draft)
        self.save.setEnabled(idle and draft and bool(self.options))
        self.config.set_editable(draft and idle)
        self.folder.setEnabled(not draft)
        self.export.setEnabled(idle and not draft and self.view.stats["completed"] > 0)
        self.open_report.setVisible(self.report is not None)
        self.clear_reference.setEnabled(idle)
        left = self.total if draft else self.view.meta["total"] - self.view.stats["completed"]
        external = self.view and self.view.meta["status"] in ("running", "paused")
        self.start.setEnabled(idle and not external and left > 0 and (not draft or bool(self.options)))
        self.start.setText(self.t("continue" if left and not draft and self.view.stats["completed"] else "start"))
        self.start.setToolTip(self.t("warning"))
        paused = active and self.runner.status == "paused"
        self.pause.setEnabled(active and not paused and not self.pausing and not self.stopping)
        self.resume.setEnabled(active and (paused or self.pausing) and not self.stopping)
        self.stop.setEnabled(active and not self.stopping)
        self.cases.buttons()
        self.history.buttons()

    def display(self):
        self.reference_bar.setVisible(bool(self.reference))
        if self.reference:
            self.reference_title.setText("B  ·  "+self.t("compare_label", name=self.reference.meta["name"]))
            self.reference_title.setToolTip(self.t("mismatch"))
        if not self.view:
            self.title.setText(self.t("draft"))
            self.status.setText(self.t("total", n=self.total))
            self.progress.setRange(0, 1)
            self.progress.setValue(0)
            return
        meta, stats = self.view.meta, self.view.stats
        name = meta["name"]
        self.title.setText(("A  ·  " if self.reference else "") + name + f"   ·   Seed {meta['seed']}")
        self.title.setToolTip(str(self.view.root))
        status = self.runner.status if self.runner else meta["status"]
        if self.stopping:
            status = "stopping"
        elif self.pausing and status != "paused":
            status = "pausing"
        self.status.setText(self.t(status) + "   ·   " + self.t("progress", done=stats["completed"],
                            total=stats["total"], success=stats["success"], failed=stats["unsuccessful"]))
        self.progress.setRange(0, stats["total"])
        self.progress.setValue(stats["completed"])

    def _forget_queries(self):
        for key in ("page", "details", "estimate", "refresh"):
            if key in self.tasks:
                self.tasks.pop(key)[0].cancel()
        self.estimate_timer.stop()
        self.cases.timer.stop()

    def new_draft(self, copy=False):
        self._forget_queries()
        self.copy_source = self.view.root if copy else None
        self.copy_meta = self.view.meta if copy else None
        self.view = self.index = self.reference = self.reference_index = self.report = None
        self.cases.clear()
        self.summary.refresh()
        self.charts.set_rows([])
        self.tabs.setCurrentWidget(self.config.setup)
        self.config.retranslate()
        if copy:
            self.schedule_estimate()
        else:
            self.config.apply_template()
        self.display()
        self.buttons()

    def schedule_estimate(self):
        if self.view or self.closed:
            return
        self.total = 0
        self.options = None
        self.display()
        if "estimate" in self.tasks:
            self.tasks.pop("estimate")[0].cancel()
        self.estimate_timer.start()
        self.buttons()

    def estimate(self):
        fields, language = self.config.read(), self.language
        self.submit("estimate", lambda: parse(fields, language), self.show_estimate)

    def show_estimate(self, result):
        self.options, self.total = result
        source = self.copy_meta
        if source and not self.options["algorithms"] and list(source["algorithms"].values()) == [source["script"]]:
            # The one-script shortcut follows an edited main path, not the original snapshot.
            self.options["algorithms"] = {next(iter(source["algorithms"])): self.options["script"]}
        n = self.options["count"]
        a = len(self.options["algorithms"] or [None])
        r = self.options["repeats"]
        description = self.t("formula", count=n, algorithms=a, repeats=r, params=self.total//(n*a*r))
        if source and preserves_fixed(source, self.options):
            self.total = source["total"]
            description = self.t("fixed", n=self.total)
        elif source and source.get("fixed"):
            description = self.t("regenerate") + "  " + description
        self.notice.setText(description)
        self.notice.setToolTip(description)
        self.display()
        self.buttons()

    def prepare(self, run):
        if self.busy or self.runner:
            return
        if run and self.total >= 10000 and W.QMessageBox.question(
                self, self.t("title"), self.t("large", n=self.total)) != W.QMessageBox.Yes:
            return
        if self.view:
            self.run()
            return
        if not self.options:
            return
        options, source = self.options, self.copy_source

        def create():
            if source:
                root = experiments.copy_config(source, directory=experiments.default_directory(), **options)
            else:
                root = experiments.create(**options)
            return open_experiment(root)

        self.message(self.t("starting") if run else self.t("busy"))
        self.submit("create", create, lambda pair: self.loaded(pair, run), exclusive=True)

    def open_folder(self, root, compare=False):
        self.message(self.t("busy"))
        self.submit("open", lambda: open_experiment(root), self.compare if compare else self.loaded, exclusive=True)

    def loaded(self, pair, run=False, baseline=None):
        self._forget_queries()
        self.index, self.view = pair
        self.total = self.view.meta["total"]
        self.report = self.options = self.copy_source = self.copy_meta = None
        self.reference_index, self.reference = baseline or (None, None)
        self.config.snapshot(self.view)
        self.config.retranslate()
        self.cases.clear()
        self.cases.mode.setCurrentIndex(0)
        self.cases.query.clear()
        self.tabs.setCurrentWidget(self.cases if baseline else self.summary)
        self.update_view(self.view, force=True)
        self.message(self.t("opened", name=self.view.meta["name"], seed=self.view.meta["seed"]))
        if run:
            self.run()

    def run(self):
        root = self.view.root
        self.submit("launch", lambda: experiments.start(root), self.started, exclusive=True)

    def started(self, runner):
        self.runner = runner
        self.next_update = self.last_chart = 0.
        self.message(self.t("running"))
        self.display()
        self.buttons()

    def pause_run(self):
        self.runner.pause()
        self.pausing = True
        self.message(self.t("pausing"))
        self.display()
        self.buttons()

    def resume_run(self):
        self.runner.resume()
        self.pausing = False
        self.message(self.t("running"))
        self.display()
        self.buttons()

    def cancel_run(self):
        self.runner.cancel()
        self.stopping = True
        self.message(self.t("stopping"))
        self.display()
        self.buttons()

    def finished(self, view, error):
        self.update_view(view, force=True)
        self.message(error or self.t(view.meta["status"]) + "   ·   " + self.t("loaded", count=view.stats["completed"]))
        if self.tabs.currentWidget() is self.history:
            self.history.refresh()

    def update_view(self, view, force=False):
        old = self.view.stats["completed"]
        self.view = view
        self.display()
        self.summary.refresh()
        if not self.runner and not self.busy:
            self.buttons()
        if self.runner and old != view.stats["completed"]:
            self.log.appendPlainText(strftime("%H:%M:%S  ") + self.status.text())
        if self.tabs.currentWidget() is self.cases and (force or old != view.stats["completed"]):
            self.cases.request()
        if self.tabs.currentWidget() is self.charts and (force or monotonic()-self.last_chart > 2):
            self.plot()

    def on_tab(self):
        page = self.tabs.currentWidget()
        if page is self.cases:
            self.cases.request()
        elif page is self.history:
            self.history.refresh()
        elif page is self.charts:
            self.plot()

    def plot(self):
        self.last_chart = monotonic()
        self.charts.set_data(self.view.chart_rows if self.view else [], self.view.stats if self.view else {},
                             compare=self.reference.chart_rows if self.reference else None)

    def compare(self, pair):
        self.reference_index, self.reference = pair or (None, None)
        self.display()
        self.summary.refresh()
        if self.tabs.currentWidget() is self.history:
            self.tabs.setCurrentWidget(self.summary)
        if self.tabs.currentWidget() is self.charts:
            self.plot()
        self.cases.request(force=True)
        self.message(self.t("mismatch") if pair else self.t("ready"))

    def reproduce(self, suite=False, replace=False):
        root = self.view.root
        row = self.cases.selected
        script = None
        if replace:
            script, _ = W.QFileDialog.getOpenFileName(self, self.t("fix"), "", "Python (*.py)")
            if not script:
                return
        baseline = self.index, self.view

        def create():
            options = dict(script=script, directory=experiments.default_directory())
            new = experiments.regression(root, **options) if suite else experiments.replay(root, row, **options)
            return open_experiment(new)

        self.message(self.t("starting"))
        self.submit("replay", create, lambda pair: self.loaded(pair, True, baseline), exclusive=True)

    def export_report(self):
        root, other = self.view.root, self.reference.root if self.reference else None

        def report_ready(path):
            self.report = Path(path)
            self.message(self.t("report_ready", path=path))
        self.message(self.t("exporting"))
        self.submit("report", lambda: write_report(root, other), report_ready, exclusive=True)

    @staticmethod
    def launch_file(path):
        if not G.QDesktopServices.openUrl(C.QUrl.fromLocalFile(str(path))):
            raise OSError(path)

    def reject(self):
        self.close()

    def showEvent(self, event):
        super().showEvent(event)
        if self.closed:
            self.closed = self.busy = False
            self.runner = None
            self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="experiment-reader")
            self.timer.start()
            if self.index:
                self.submit("refresh", self.index.refresh, self.update_view)
            else:
                self.schedule_estimate()
            self.buttons()

    def closeEvent(self, event):
        if self.runner or any(k in self.tasks for k in ("create", "launch", "replay")):
            if W.QMessageBox.question(self, self.t("title"), self.t("close_confirm"),
                                      W.QMessageBox.Yes | W.QMessageBox.No, W.QMessageBox.No) != W.QMessageBox.Yes:
                event.ignore()
                return
        self.closed = True
        self.timer.stop()
        self.estimate_timer.stop()
        self.cases.timer.stop()
        if self.runner:
            self.runner.cancel()
            self.runner.join(1.5)
        if "launch" in self.tasks:
            self.tasks["launch"][0].add_done_callback(_stop_after_launch)
        self.tasks.clear()
        self.pool.shutdown(wait=False, cancel_futures=True)
        event.accept()
