"""Dockable standalone Python, unittest, profile and per-project package tools."""
import os
from pathlib import Path

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .interface_resources import theme
from .python_tools_text import CAPTIONS
from .pytools import environment, runner


def row(*widgets):
    layout = W.QHBoxLayout()
    for widget in widgets:
        layout.addWidget(widget)
    return layout


class PythonTools(W.QDialog):
    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.root = environment.project_root(host.project.root)
        self.language = host.property("uiLanguage") or "zh"
        self.resize(920, 690)
        self.captions, self.tables = [], []
        self.task = self.last = None
        self.job_error = self.last_log = ""
        self.timer = C.QTimer(self, interval=100)
        self.timer.timeout.connect(self.tick)
        self.path = W.QLineEdit(readOnly=True)
        self.kind = W.QLabel(objectName="heading")
        self.tabs = W.QTabWidget()
        self.make_script()
        self.make_tests()
        self.make_environment()
        self.log = W.QPlainTextEdit(readOnly=True, objectName="pythonLog")
        self.log.setLineWrapMode(W.QPlainTextEdit.NoWrap)
        self.log.setMinimumHeight(80)
        self.log.setMaximumBlockCount(1800)
        splitter = W.QSplitter(C.Qt.Vertical, childrenCollapsible=False)
        splitter.addWidget(self.tabs)
        splitter.addWidget(self.log)
        splitter.setSizes([400, 142])
        self.timeout = W.QSpinBox(minimum=1, maximum=86400, value=120)
        self.stop = self.button("stop", self.cancel)
        self.status = W.QLabel(wordWrap=True, textFormat=C.Qt.PlainText)
        self.status.setTextInteractionFlags(C.Qt.TextSelectableByMouse)
        self.status.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Preferred)
        box = W.QVBoxLayout(self)
        box.addLayout(row(self.kind, self.path))
        box.addWidget(self.label("trust", heading=True))
        box.addWidget(splitter, 1)
        footer = row(self.status, self.label("timeout_s"), self.timeout, self.stop)
        footer.setStretch(0, 1)
        box.addLayout(footer)
        self.set_theme(host.property("uiTheme") or "light")
        self.set_language(self.language)

    def t(self, key, **values):
        return CAPTIONS[key][int(self.language == "en")].format(**values)

    def button(self, name, callback):
        b = W.QPushButton(self.t(name), objectName="py_"+name, autoDefault=False)
        self.captions.append((b, name))

        def guarded():
            try:
                callback()
            except Exception as exc:
                self.job_error = str(exc)
                self.update_status()
        b.clicked.connect(guarded)
        return b

    def label(self, key, heading=False):
        caption = W.QLabel(self.t(key), textFormat=C.Qt.PlainText, wordWrap=True,
                           objectName="heading" if heading else "muted")
        self.captions.append((caption, key))
        return caption

    def table(self, keys):
        table = W.QTreeWidget(rootIsDecorated=False, alternatingRowColors=True, uniformRowHeights=True)
        table.setColumnCount(len(keys))
        table.header().setStretchLastSection(False)
        table.header().setSectionResizeMode(W.QHeaderView.Interactive)
        table.header().setMinimumSectionSize(66)
        table.setSortingEnabled(True)
        table.sortByColumn(0, C.Qt.AscendingOrder)
        table.setMinimumHeight(112)
        if len(keys) == 2:
            table.header().setSectionResizeMode(0, W.QHeaderView.Stretch)
            table.setColumnWidth(1, 170)
        self.tables.append((table, keys))
        return table

    def page(self, key):
        page = W.QWidget()
        page.setAttribute(C.Qt.WA_StyledBackground, True)
        page.setProperty("pythonPage", True)
        self.tabs.addTab(page, self.t(key))
        return W.QVBoxLayout(page)

    def make_script(self):
        page = self.page("script")
        self.script = W.QLineEdit()
        self.run = self.button("run", lambda: self.begin("run", script=self.script.text()))
        self.profile = self.button("profile", lambda: self.begin("profile", script=self.script.text()))
        self.functions = self.table(("function", "calls", "primitive", "own", "total", "line", "filename"))
        for index, width in enumerate((175, 75, 115, 105, 120, 66, 235)):
            self.functions.setColumnWidth(index, width)
        self.functions.sortByColumn(4, C.Qt.DescendingOrder)
        self.function_total = W.QLabel()
        self.local_functions = W.QCheckBox(self.t("project_only"), checked=True)
        self.captions.append((self.local_functions, "project_only"))
        self.local_functions.toggled.connect(self.profile_summary)
        page.addWidget(self.label("script_tip"))
        page.addLayout(row(self.script, self.button("browse", self.browse_script)))
        page.addLayout(row(self.run, self.profile, self.local_functions, self.function_total))
        page.addWidget(self.functions, 1)
        page.addWidget(self.label("profile_tip"))
        self.script.textChanged.connect(self.clear_profile)

    def make_tests(self):
        page = self.page("tests")
        self.directory = W.QLineEdit("tests" if (self.root/"tests").is_dir() else ".")
        self.cases = self.table(("case", "outcome"))
        self.discover = self.button("discover", lambda: self.begin("discover", directory=self.directory.text()))
        self.one = self.button("one", lambda: self.begin("test", directory=self.directory.text(),
                                                        test=self.cases.currentItem().text(0)))
        self.all = self.button("all", lambda: self.begin("test", directory=self.directory.text()))
        page.addWidget(self.label("test_tip"))
        page.addLayout(row(self.directory, self.button("browse", self.browse_directory)))
        page.addLayout(row(self.discover, self.one, self.all))
        page.addWidget(self.cases, 1)
        self.directory.textChanged.connect(self.cases.clear)
        self.cases.currentItemChanged.connect(lambda current, _: self.one.setEnabled(current is not None))

    def make_environment(self):
        page = self.page("environment")
        self.packages = self.table(("package", "version"))
        self.refresh = self.button("packages", lambda: self.begin("packages"))
        self.create = self.button("create", self.create_environment)
        self.probe = self.button("probe", self.pick_interpreter)
        self.package = W.QLineEdit()
        self.wheel = self.button("wheel", self.pick_wheel)
        self.install = self.button("install", lambda: self.modify("install", self.package.text()))
        self.uninstall = self.button("uninstall", lambda: self.modify("uninstall", self.packages.currentItem().text(0)))
        page.addWidget(self.label("packages_tip"))
        page.addLayout(row(self.probe, self.create, self.refresh))
        page.addWidget(self.packages, 1)
        page.addLayout(row(self.package, self.wheel, self.install, self.uninstall))
        self.packages.currentItemChanged.connect(lambda current, _: self.update_enabled())
        self.package.textChanged.connect(self.update_enabled)

    def set_language(self, code):
        self.language = code
        self.setProperty("uiLanguage", code)
        self.setWindowTitle(self.t("title"))
        for n, key in enumerate(("script", "tests", "environment")):
            self.tabs.setTabText(n, self.t(key))
        for table, keys in self.tables:
            table.setHeaderLabels([self.t(key) for key in keys])
        for caption, key in self.captions:
            caption.setText(self.t(key))
        self.package.setPlaceholderText(self.t("requirement"))
        self.log.setPlaceholderText(self.t("empty"))
        self.log.setAccessibleName(self.t("log"))
        if self.cases.topLevelItemCount():
            self.cases.setSortingEnabled(False)
            for i in range(self.cases.topLevelItemCount()):
                item = self.cases.topLevelItem(i)
                item.setText(1, self.t(item.data(1, C.Qt.UserRole)))
            self.cases.setSortingEnabled(True)
        self.refresh_environment()
        self.update_status()
        self.profile_summary()

    def set_theme(self, name):
        self.setProperty("uiTheme", name)
        self.colors = theme(name)
        self.setStyleSheet("""
            QWidget[pythonPage="true"] {{background: {background};}}
            QTreeWidget {{alternate-background-color: {background};}}
            QHeaderView {{background: {surface};}}
            QPlainTextEdit#pythonLog {{font-family:{editor_font}; background:{surface};}}
            QPushButton#py_run:enabled {{background: {primary}; color: white; font-weight: 600;}}
            QPushButton#py_stop:enabled {{color: {error}; font-weight: 600;}}
        """.format(**self.colors))
        self.color_cases()

    def color_cases(self):
        shades = {"pass": "success", "fail": "error", "error": "error", "unexpected": "error",
                  "expected": "warning", "skip": "warning"}
        for n in range(self.cases.topLevelItemCount()):
            item = self.cases.topLevelItem(n)
            token = shades.get(item.data(1, C.Qt.UserRole), "muted")
            item.setForeground(1, G.QColor(self.colors[token]))

    def refresh_environment(self):
        path = environment.active(self.root)
        if self.path.text() and self.path.text() != str(path):
            self.packages.clear()
            self.cases.clear()
            self.clear_profile()
        self.path.setText(str(path))
        self.path.setToolTip(str(path))
        self.path.setCursorPosition(len(self.path.text()))
        self.writable = environment.managed(self.root, path)
        self.kind.setText(self.t("managed" if self.writable else "readonly" if environment.interpreter_for(self.root)
                                 else "builtin"))
        self.update_enabled()

    def environment_changed(self):
        self.refresh_environment()
        editor = self.host.workbenches.get("editor")
        if hasattr(editor, "intelligence"):
            editor.intelligence.environment_changed()

    def update_enabled(self):
        busy = self.task is not None
        self.tabs.setEnabled(not busy)
        self.stop.setEnabled(busy)
        self.timeout.setEnabled(not busy)
        self.one.setEnabled(self.cases.currentItem() is not None)
        self.package.setEnabled(self.writable)
        self.wheel.setEnabled(self.writable)
        self.install.setEnabled(self.writable and bool(self.package.text().strip()))
        selected = self.packages.currentItem()
        self.uninstall.setEnabled(self.writable and selected is not None and selected.text(0).lower() != "pip")

    def select_script(self, path):
        if self.task:
            return
        script = environment.inside(self.root, path, script=True)
        self.script.setText(str(script.relative_to(self.root)))
        self.tabs.setCurrentIndex(0)

    def browse_script(self):
        path, _ = W.QFileDialog.getOpenFileName(self, self.t("script"), str(self.root), "Python (*.py)")
        if path:
            self.select_script(path)

    def browse_directory(self):
        folder = W.QFileDialog.getExistingDirectory(self, self.t("tests"), str(self.root))
        if folder:
            path = environment.inside(self.root, folder)
            self.directory.setText(str(path.relative_to(self.root)))

    def pick_interpreter(self):
        path, _ = W.QFileDialog.getOpenFileName(self, self.t("probe"), self.path.text(),
                                                "Python (python*.exe)" if os.name == "nt" else "Python (python*)")
        if path:
            self.begin("probe", python=path)

    def create_environment(self):
        python = self.path.text()
        if self.confirm(self.t("create_confirm", python=python)):
            self.begin("create", python=python)

    def pick_wheel(self):
        path, _ = W.QFileDialog.getOpenFileName(self, self.t("wheel"), str(self.root), "Wheel (*.whl)")
        if path:
            self.package.setText(path)

    def confirm(self, text):
        return W.QMessageBox.question(self, self.t("title"), text, W.QMessageBox.Yes | W.QMessageBox.No,
                                      W.QMessageBox.No) == W.QMessageBox.Yes

    def modify(self, action, value):
        package = environment.package_request(action, value)
        python = self.path.text()
        if self.confirm(self.t("confirm", action=self.t(action), package=package, python=python)):
            self.begin(action, package=package, python=python)

    def begin(self, action, **options):
        if self.task:
            return
        if self.root != Path(self.host.project.root).resolve():
            raise ValueError(self.t("changed"))
        options.setdefault("python", self.path.text())
        try:
            self.task = runner.start(self.root, action, timeout=self.timeout.value(), **options)
        except environment.InterpreterChanged:
            self.environment_changed()
            raise ValueError(self.t("interpreter_changed")) from None
        # A dock can be discarded via deleteLater(), bypassing closeEvent.
        self._on_destroy = self.destroyed.connect(self.task.cancel)
        self.last = None
        self.job_error = self.last_log = ""
        self.log.clear()
        if action == "profile":
            self.clear_profile()
        if action in ("test", "discover") and "test" not in options:
            self.cases.clear()
        elif action == "test" and self.cases.currentItem() is not None:
            selected = self.cases.currentItem()
            selected.setText(1, self.t("pending"))
            selected.setData(1, C.Qt.UserRole, "pending")
            self.color_cases()
        if action in ("install", "uninstall"):
            self.packages.clear()
        self.update_enabled()
        self.update_status()
        self.timer.start()

    def cancel(self):
        if self.task:
            self.task.cancel()
            self.stop.setEnabled(False)

    def closeEvent(self, event):
        self.cancel()
        super().closeEvent(event)

    def reject(self):
        self.cancel()
        super().reject()

    def update_status(self):
        task = self.task or self.last
        if self.job_error:
            text = self.job_error
        elif not task:
            text = self.t("ready")
        else:
            text = f"{self.t(task.action)} · {self.t(task.status)} · {task.elapsed:.2f} s"
            if task.result.get("version"):
                text += " · Python "+task.result["version"]
            if task.result.get("tests") == []:
                text += " · "+self.t("none")
            if task.result.get("error"):
                text += " · "+task.result["error"].splitlines()[0][:180]
        self.status.setText(text)

    def tick(self):
        task = self.task
        finished = not task.is_alive()
        content = task.log
        if content != self.last_log:
            self.last_log = content
            self.log.setPlainText(content.replace("\r\n", "\n"))
            self.log.moveCursor(G.QTextCursor.End)
        self.update_status()
        if not finished:
            return
        self.timer.stop()
        C.QObject.disconnect(self._on_destroy)
        self.last, self.task = task, None
        try:
            self.present(task)
        except Exception as exc:
            self.job_error = str(exc)
            self.update_status()
        self.update_enabled()

    def clear_profile(self):
        self.profile_stats = None
        self.functions.clear()
        self.profile_summary()

    def profile_summary(self):
        data = getattr(self, "profile_stats", None)
        if not data:
            self.function_total.clear()
            return
        visible = 0
        for index in range(self.functions.topLevelItemCount()):
            item = self.functions.topLevelItem(index)
            hide = self.local_functions.isChecked() and not item.data(6, C.Qt.UserRole)
            item.setHidden(hide)
            visible += int(not hide)
        self.function_total.setText(self.t("total_summary", count=data["total_functions"],
                                           visible=visible, seconds=data["seconds"]))

    def present(self, task):
        data = task.result
        if task.status in ("timeout", "cancelled"):
            return
        if task.action == "probe" and task.status != "success":
            return
        changed = environment.active(self.root) != task.python
        modified = task.action in ("probe", "create", "install", "uninstall") and task.status == "success"
        if changed or modified or self.path.text() != str(task.python):
            self.environment_changed()
        if changed:
            # A different window may have selected another interpreter while
            # this task was running. Never label the old package list as current.
            raise ValueError(self.t("interpreter_changed"))
        if "packages" in data:
            self.packages.clear()
            self.packages.addTopLevelItems([W.QTreeWidgetItem([name, version]) for name, version in data["packages"]])
        if "tests" in data:
            # Rerunning one test keeps the discovered list in place.
            existing = {self.cases.topLevelItem(i).text(0): self.cases.topLevelItem(i)
                        for i in range(self.cases.topLevelItemCount())}
            rows = []
            for name, status in data["tests"]:
                row = existing.get(name)
                if row is None:
                    row = W.QTreeWidgetItem([name])
                    rows.append(row)
                row.setText(1, self.t(status))
                row.setData(1, C.Qt.UserRole, status)
                row.setToolTip(0, name)
            self.cases.addTopLevelItems(rows)
            self.color_cases()
        if "functions" in data:
            rows = []
            for name, file, line, calls, primitive, own, total in data["functions"]:
                item = W.QTreeWidgetItem()
                path = Path(file)
                local = path.is_relative_to(self.root)
                item.setData(6, C.Qt.UserRole, local)
                filename = str(path.relative_to(self.root)) if local else file
                for col, value in enumerate((name, calls, primitive, round(own, 6), round(total, 6), line, filename)):
                    item.setData(col, C.Qt.DisplayRole, value)
                    item.setToolTip(col, file if col == 6 else str(value))
                rows.append(item)
            self.functions.addTopLevelItems(rows)
            self.profile_stats = data
            self.profile_summary()
