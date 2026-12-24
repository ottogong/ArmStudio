"""Application commands and live, per-user presentation preferences."""
import json

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
from shiboken6 import isValid

from .commands import CommandRegistry, normalized
from .example_workspace import settings_directory
from .interface_resources import CAPTIONS, LANGUAGES, THEMES, catalog, text
from .interface_theme import apply_theme
from .project import atomic_write


def _translate_fixed(window, language, initial=False):
    """Bind only fixed controls at construction. Do not walk models or edit user text."""
    def apply(widget, getter, setter):
        key = widget.property("uiTextId")
        value = getter()
        if not key and initial:
            key = CAPTIONS.get(value)
            if key:
                widget.setProperty("uiTextId", key)
        if key and value in {text(key, code) for code in LANGUAGES}:
            setter(text(key, language))

    for menu in window.findChildren(W.QMenu):
        apply(menu, menu.title, menu.setTitle)
    for button in window.findChildren(W.QAbstractButton):
        if isinstance(button, W.QToolButton) and button.defaultAction() is not None:
            continue
        apply(button, button.text, button.setText)
    for label in window.findChildren(W.QLabel):
        if label.objectName() not in {"poseReadout", "jointFeedback", "liveContacts", "observationReadout"}:
            apply(label, label.text, label.setText)
    for cls in (W.QPlainTextEdit, W.QLineEdit):
        for field in window.findChildren(cls):
            apply(field, field.placeholderText, field.setPlaceholderText)


class Interface:
    def __init__(self, host):
        self.host = host
        self.language, self.theme = "zh", "light"
        self.preferences = None
        from .block_sync import _undo_action
        _undo_action(host)
        self._menus()
        self.commands = CommandRegistry(host)
        self._load()
        self.commands.apply(self.commands.overrides)
        host.setProperty("uiLanguage", self.language)
        host.findChild(W.QToolButton, "newExperiment").setStyleSheet("")
        self._theme()
        self._language(initial=True)
        for key, window in host.workbenches.items():
            self.bind_tool(key, window)
        # Reuse the same QAction instances in the context menu without changing
        # the viewport's right-drag or the editor's native text menu.
        bar = host.workspace.bar
        bar.setContextMenuPolicy(C.Qt.ContextMenuPolicy.ActionsContextMenu)
        for key in ("simulation.start", "simulation.pause", "simulation.step",
                    "simulation.reset", "workspace.commands", "settings.preferences"):
            bar.addAction(self.commands.items[key].action)
        host.device_timer.timeout.connect(self.refresh_device)
        self.refresh_device()

    def tr(self, key, **values):
        return text(key, self.language, **values)

    def _menus(self):
        host = self.host
        self.devices = host.menuBar().addMenu(text("group.hardware"))
        for name in ("hardware", "hardware_motion", "hardware_feedback"):
            self.devices.addAction(host.findChild(G.QAction, "action_" + name))
        self.devices.addSeparator()
        self.device_actions = {}
        for name in ("connect", "disconnect", "stop"):
            action = host._action(self.devices, "device_" + name, text("hardware." + name),
                                  lambda n=name: self._device(n))
            action.setAutoRepeat(False)
            self.device_actions[name] = action
        self.menu = host.menuBar().addMenu(text("menu.settings"))
        self.lang_menu = self.menu.addMenu(text("settings.language"))
        self.lang_choices = self._choices(self.lang_menu, LANGUAGES, self.set_language)
        self.theme_menu = self.menu.addMenu(text("settings.theme"))
        self.theme_choices = self._choices(self.theme_menu, THEMES, self.set_theme)
        host._action(self.menu, "preferences", text("settings.preferences"), self.show_preferences)
        self.devices.aboutToShow.connect(self.refresh_device)

    @staticmethod
    def _choices(menu, codes, callback):
        group = G.QActionGroup(menu)
        choices = {}
        for code in codes:
            action = menu.addAction(code)
            group.addAction(action)
            action.setCheckable(True)
            action.triggered.connect(lambda _, value=code: callback(value))
            choices[code] = action
        return choices

    def refresh_device(self):
        state = self.host.hardware.status()["state"]
        idle = state in ("disconnected", "fault")
        self.device_actions["connect"].setEnabled(idle)
        self.device_actions["disconnect"].setEnabled(state in ("connected", "holding", "running"))
        self.device_actions["stop"].setEnabled(state in ("connected", "holding", "running"))

    def _device(self, name):
        self.refresh_device()
        if not self.device_actions[name].isEnabled():
            return
        if name == "stop":
            self.host.device_stop.click()
            return
        if name == "disconnect":
            # Never turn a request to disconnect into a reconnect on a fault race.
            self.host.hardware.disconnect()
            return
        # A hidden panel may have stale port selections. Reveal it first.
        panel = self.host.workbenches.get("hardware")
        if panel is None or not panel.isVisible():
            self.host.show_tool("hardware")
            self.host.statusBar().showMessage(self.tr("settings.error.panel"), 8000)
            return
        self.refresh_device()
        if self.device_actions[name].isEnabled() and panel.buttons["connect"].isEnabled():
            panel.buttons["connect"].click()

    def _load(self):
        try:
            data = json.loads((settings_directory() / "interface.json").read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("version") != 1:
                raise ValueError()
            language, name = data.get("language"), data.get("theme")
            if language not in LANGUAGES or name not in THEMES:
                raise ValueError()
            changes = data.get("shortcuts", {})
            if not isinstance(changes, dict) or any(not isinstance(v, str) for v in changes.values()):
                raise ValueError()
            changes = {k: v for k, v in changes.items() if k in self.commands.items}
            if self.commands.conflict(changes):
                raise ValueError()
            self.language, self.theme, self.commands.overrides = language, name, changes
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            self.host.statusBar().showMessage(self.tr("settings.error.load"), 8000)

    def _save(self, **changes):
        data = dict(version=1, language=self.language, theme=self.theme, shortcuts=self.commands.overrides)
        data.update(changes)
        try:
            atomic_write(settings_directory() / "interface.json", json.dumps(data, indent=2).encode())
        except OSError as exc:
            self.host.statusBar().showMessage(self.tr("settings.error.save", error=exc), 10000)
            self._checked()
            return False
        return True

    def set_language(self, code):
        if code in LANGUAGES and self.language != code and self._save(language=code):
            self.language = code
            self._language()

    def set_theme(self, name):
        if name in THEMES and self.theme != name and self._save(theme=name):
            self.theme = name
            self._theme()

    def set_shortcut(self, key, sequence):
        changes = dict(self.commands.overrides)
        seq = normalized(sequence)
        if seq is None:
            return self.tr("settings.error.reserved")
        if seq == self.commands.items[key].default:
            changes.pop(key, None)
        else:
            changes[key] = seq
        issue = self.commands.conflict(changes)
        if issue:
            code, keys = issue
            if code == "settings.error.conflict":
                return self.tr(code, command=next(k for k in keys if k != key))
            return self.tr(code)
        return self._apply_keys(changes)

    def reset_shortcuts(self):
        return self._apply_keys({})

    def _apply_keys(self, changes):
        if not self._save(shortcuts=changes):
            return self.tr("settings.error.save", error="")
        self.commands.apply(changes)
        self.host.workspace.update_search()
        self._tips()
        editor = self.host.workbenches.get("editor")
        if editor is not None:
            editor.project_sources.refresh()
        return ""

    def _checked(self):
        self.lang_choices[self.language].setChecked(True)
        self.theme_choices[self.theme].setChecked(True)

    def _theme(self):
        self._checked()
        apply_theme(self.host, self.theme)
        for area in self.host.workspace.board.leaves():
            area.header.retranslate()
        for window in self.host.workbenches.values():
            self._tool_theme(window)

    def _tool_theme(self, window):
        window.setProperty("uiTheme", self.theme)
        if hasattr(window, "set_theme"):
            window.set_theme(self.theme)

    def _language(self, initial=False):
        host = self.host
        host.setProperty("uiLanguage", self.language)
        self._checked()
        self.devices.setTitle(self.tr("group.hardware"))
        self.lang_menu.setTitle(self.tr("settings.language"))
        self.lang_choices["zh"].setText("简体中文")
        self.lang_choices["en"].setText("English")
        self.theme_menu.setTitle(self.tr("settings.theme"))
        for key, choice in self.theme_choices.items():
            choice.setText(self.tr("settings." + key))
        _translate_fixed(host, self.language, initial)
        self._action_text()
        self._tips()
        host.viewport.tools.retranslate()
        for code in ("zh", "en"):
            for key in ("ui.mouse", "ui.tip_drag", "ui.tip_pick", "ui.trial_running", "ui.placement_help"):
                if host.view_help.text() == text(key, code):
                    host.view_help.setText(self.tr(key))
                    host.view_help.setToolTip(self.tr(key))
        short = {"action_scene_placement": "ui.place", "action_placement_undo": "ui.undo",
                 "action_placement_redo": "ui.redo", "action_reach_view": "ui.reach"}
        for button in host.findChildren(W.QToolButton):
            action = button.defaultAction()
            if action and action.objectName() in short:
                button.setText(self.tr(short[action.objectName()]))
        host.workspace._set_pages()
        host.workspace.update_search()
        for key, window in host.workbenches.items():
            self._tool_language(key, window, initial)
        for area in host.workspace.board.leaves():
            area.header.retranslate()
        if not initial and host.runner is not None:
            host._readout_labels(host.session.state())
        host._device_status()

    def _action_text(self):
        for entry in self.commands.items.values():
            action = entry.action
            if action is None or not isValid(action) or entry.key not in catalog():
                continue
            key = entry.key
            if key == "simulation.teach" and self.host.session.teach.active:
                key = "simulation.teach_end"
            if key == "editor.run":
                editor = self.host.workbenches.get("editor")
                if editor is None:
                    continue
                if editor._pause() is not None:
                    key = "editor.resume"
                elif editor.sources.stack.currentWidget() is not editor.code:
                    key = "editor.run_entry"
            action.setText(self.tr(key, speed=f"{self.host.live_speed:g}"))

    def _tips(self):
        for entry in self.commands.items.values():
            action = entry.action
            key = "description." + entry.key
            if action is not None and isValid(action) and key in catalog():
                hotkey = self.commands.current(entry.key)
                action.setToolTip(self.tr(key) + (f" ({hotkey})" if hotkey else ""))

    def bind_tool(self, key, window):
        if key == "editor":
            self.commands.attach_editor(window)
            self._action_text()
            self._tips()
        self._tool_theme(window)
        self._tool_language(key, window, True)

    def _tool_language(self, key, window, initial):
        window.setProperty("uiLanguage", self.language)
        if hasattr(window, "set_language"):
            window.set_language(self.language)
        elif key in ("editor", "vision", "desk_cv", "planning", "waypoints", "runs",
                     "replay", "gamepad", "encoder_live", "arduino", "instruments"):
            _translate_fixed(window, self.language, initial)
            if key == "editor":
                window._title()
                window._cursor()
                window.intelligence.render_labels()

    def show_preferences(self):
        if self.preferences is None:
            from .shortcut_dialog import ShortcutDialog
            self.preferences = ShortcutDialog(self)
        self.preferences.refresh()
        self.preferences.show()
        self.preferences.raise_()
        self.preferences.activateWindow()
