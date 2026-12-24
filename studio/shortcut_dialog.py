"""Keyboard preferences backed by the same commands used by menus and tools."""
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .commands import PORTABLE
from .interface_resources import LANGUAGES, THEMES, catalog, text


class ShortcutDialog(W.QDialog):
    def __init__(self, interface):
        super().__init__(interface.host)
        self.interface = interface
        self.commands = interface.commands
        self.setObjectName("interfacePreferences")
        self.setWindowModality(C.Qt.WindowModality.WindowModal)
        screen = self.screen().availableGeometry()
        self.resize(min(860, screen.width()-40), min(610, screen.height()-60))
        box = W.QVBoxLayout(self)
        bar = W.QHBoxLayout()
        box.addLayout(bar)
        self.lang_label = W.QLabel()
        self.language = W.QComboBox()
        self.language.addItems(["简体中文", "English"])
        self.theme_label = W.QLabel()
        self.theme = W.QComboBox()
        self.query = W.QLineEdit()
        self.query.setObjectName("shortcutSearch")
        self.query.setClearButtonEnabled(True)
        for widget in (self.lang_label, self.language, self.theme_label, self.theme):
            bar.addWidget(widget)
        bar.addWidget(self.query, 1)
        self.tree = W.QTreeWidget()
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setColumnCount(4)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, W.QHeaderView.ResizeMode.Stretch)
        for column in (1, 2, 3):
            self.tree.header().setSectionResizeMode(column, W.QHeaderView.ResizeMode.ResizeToContents)
        box.addWidget(self.tree, 1)
        self.description = W.QLabel()
        self.description.setTextFormat(C.Qt.TextFormat.PlainText)
        self.description.setWordWrap(True)
        box.addWidget(self.description)
        actions = W.QHBoxLayout()
        box.addLayout(actions)
        self.sequence = W.QKeySequenceEdit()
        self.sequence.setMaximumSequenceLength(1)
        self.sequence.setClearButtonEnabled(True)
        actions.addWidget(self.sequence, 1)
        self.buttons = {}
        for name, callback in (("clear", self.sequence.clear), ("apply", self.apply),
                               ("reset", self.reset), ("close", self.close)):
            button = W.QPushButton()
            button.setAutoDefault(False)
            button.clicked.connect(callback)
            actions.addWidget(button)
            self.buttons[name] = button
        self.note = W.QLabel()
        self.note.setWordWrap(True)
        self.note.setTextFormat(C.Qt.TextFormat.PlainText)
        box.addWidget(self.note)
        self.query.textChanged.connect(self.fill)
        self.tree.currentItemChanged.connect(self.selected)
        self.language.activated.connect(self.switch_language)
        self.theme.activated.connect(self.switch_theme)

    def switch_language(self, index):
        self.interface.set_language(LANGUAGES[index])
        self.refresh()

    def switch_theme(self, index):
        self.interface.set_theme(THEMES[index])
        self.theme.setCurrentIndex(THEMES.index(self.interface.theme))

    def refresh(self):
        tr = self.interface.tr
        self.setWindowTitle(tr("settings.preferences").rstrip("…"))
        self.query.setPlaceholderText(tr("settings.search"))
        self.lang_label.setText(tr("settings.language"))
        self.language.setCurrentIndex(LANGUAGES.index(self.interface.language))
        self.theme_label.setText(tr("settings.theme"))
        self.theme.clear()
        self.theme.addItems([tr("settings." + name) for name in THEMES])
        self.theme.setCurrentIndex(THEMES.index(self.interface.theme))
        self.tree.setHeaderLabels([tr(k) for k in ("finder.command", "finder.group",
                                                    "settings.current", "settings.default")])
        for name, button in self.buttons.items():
            button.setText(tr("ui.close" if name == "close" else "settings." + name))
        self.note.setText(tr("settings.changes"))
        self.fill()

    def current_key(self):
        item = self.tree.currentItem()
        return item.data(0, C.Qt.ItemDataRole.UserRole) if item else None

    def label(self, key):
        if key in catalog():
            return self.interface.tr(key, speed=f"{self.interface.host.live_speed:g}")
        return self.commands.items[key].action.text()

    def fill(self):
        previous = self.current_key()
        terms = self.query.text().casefold().split()
        selected = None
        with C.QSignalBlocker(self.tree):
            self.tree.clear()
            for key, entry in sorted(self.commands.items.items()):
                row = [self.label(key), self.interface.tr("group." + entry.group),
                       self.commands.current(key), entry.default]
                terms_text = " ".join([key, text(key), text(key, "en"), *row]).casefold()
                if not all(part in terms_text for part in terms):
                    continue
                item = W.QTreeWidgetItem(self.tree, row)
                item.setData(0, C.Qt.ItemDataRole.UserRole, key)
                item.setToolTip(0, key)
                if key == previous:
                    selected = item
            self.tree.setCurrentItem(selected or self.tree.topLevelItem(0))
        self.selected()

    def selected(self):
        key = self.current_key()
        self.buttons["apply"].setEnabled(bool(key))
        self.sequence.setEnabled(bool(key))
        self.sequence.setKeySequence(G.QKeySequence(self.commands.current(key) if key else ""))
        if key:
            info = "description." + key
            detail = self.interface.tr(info) if info in catalog() else self.label(key)
            self.description.setText(f"{key}    ·    {detail}")
        else:
            self.description.setText(self.interface.tr("finder.none"))

    def apply(self):
        key = self.current_key()
        if key:
            error = self.interface.set_shortcut(key, self.sequence.keySequence().toString(PORTABLE))
            self.note.setText(error or self.interface.tr("settings.changes"))
            if not error:
                self.fill()

    def reset(self):
        error = self.interface.reset_shortcuts()
        self.note.setText(error or self.interface.tr("settings.changes"))
        self.fill()
