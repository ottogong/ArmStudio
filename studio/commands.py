"""Reusable QAction registry. Editor bindings exist even before the first editor is opened."""
from dataclasses import dataclass

from PySide6 import QtCore as C, QtGui as G
from shiboken6 import isValid

from .interface_resources import catalog, text


EDITOR_DEFAULTS = {
    "new": "Ctrl+N", "open": "Ctrl+O", "save": "Ctrl+S", "run": "F5",
    "breakpoint": "F9", "next": "F10", "into": "F11", "out": "Shift+F11",
    "reference": "F1", "stop": "Shift+F5", "save_all": "Ctrl+Alt+S",
    "project_sources": "Ctrl+P", "runtime": "", "find": "Ctrl+F",
    "replace": "Ctrl+H", "findNext": "F3", "findPrev": "Shift+F3", "goto": "Ctrl+G",
    "diagnostics": "Ctrl+Shift+M", "definition": "F12", "references": "Shift+F12",
    "hover": "Ctrl+I", "rename": "F2", "undo_symbol": "", "format": "Ctrl+Alt+L",
    "python_tools": "",
}
# Native text editing, window management, file tree, tab traversal and tracebacks.
RESERVED = {
    "Ctrl+A", "Ctrl+C", "Ctrl+X", "Ctrl+V", "Ctrl+Z", "Ctrl+Y", "Ctrl+Shift+Z",
    "Ctrl+Shift+V", "Ctrl+Insert", "Shift+Insert", "Alt+F4", "Alt+Space",
    "Ctrl+W", "Ctrl+B", "Ctrl+Tab", "Ctrl+Shift+Tab", "F4", "Shift+F4",
}
PORTABLE = G.QKeySequence.SequenceFormat.PortableText


def identifier(name):
    if name in ("device_connect", "device_disconnect", "device_stop"):
        return "hardware." + name[7:]
    if name.startswith("workspace_"):
        return "workspace." + name[10:]
    for group in ("project", "simulation", "workspace", "model", "scene", "scripts",
                  "hardware", "settings", "help", "tools"):
        key = group + "." + name
        if key in catalog():
            return key
    return "tools." + name


def normalized(value):
    if value == "":
        return ""
    seq = G.QKeySequence.fromString(value, PORTABLE)
    key = seq.toString(PORTABLE)
    if not key or seq.count() != 1 or key in RESERVED:
        return None
    combo = seq[0]
    flags = combo.keyboardModifiers()
    function = C.Qt.Key.Key_F1 <= combo.key() <= C.Qt.Key.Key_F35
    if not function:
        if not flags & C.Qt.KeyboardModifier.ControlModifier:
            return None
        # Never bind typing, word navigation, viewport arrows or deletion.
        if not (C.Qt.Key.Key_0 <= combo.key() <= C.Qt.Key.Key_9 or
                C.Qt.Key.Key_A <= combo.key() <= C.Qt.Key.Key_Z or
                combo.key() == C.Qt.Key.Key_Space and flags & C.Qt.KeyboardModifier.AltModifier):
            return None
    return key


@dataclass
class Command:
    key: str
    name: str
    default: str
    action: G.QAction | None = None

    @property
    def group(self):
        return self.key.split(".", 1)[0]

    def enabled(self):
        return (self.action is not None and isValid(self.action)
                and self.action.isEnabled() and self.action.isVisible())

    def invoke(self):
        if self.enabled():
            self.action.trigger()
            return True
        return False


class CommandRegistry:
    def __init__(self, host):
        self.host = host
        self.items = {}
        self.overrides = {}
        for action in host.findChildren(G.QAction, options=C.Qt.FindChildOption.FindDirectChildrenOnly):
            name = action.objectName()
            if name.startswith("action_"):
                self.register(action, identifier(name[7:]), name[7:])
        for name, shortcut in EDITOR_DEFAULTS.items():
            key = "editor." + name
            self.items[key] = Command(key, "editor_" + name, shortcut)

    def register(self, action, key, name):
        if key in self.items:
            raise ValueError(f"Duplicate command ID {key}")
        action.setProperty("commandId", key)
        self.items[key] = Command(key, name, action.shortcut().toString(PORTABLE), action)

    def attach_editor(self, editor):
        for name in EDITOR_DEFAULTS:
            entry = self.items["editor." + name]
            action = editor.actions.get(name)
            if action is None:
                action = editor.findChild(G.QAction, "editor_" + name)
            if action is not None:
                entry.action = action
                action.setProperty("commandId", entry.key)
                action.setShortcut(self.current(entry.key))

    def active(self, entry):
        if entry.group == "editor":
            editor = self.host.workbenches.get("editor")
            if not editor or not isValid(editor) or not editor.isVisible():
                return False
        return entry.enabled()

    def trigger(self, key):
        entry = self.items[key]
        return self.active(entry) and entry.invoke()

    def current(self, key):
        return self.overrides.get(key, self.items[key].default)

    def entries(self, language):
        for entry in self.items.values():
            if entry.key == "workspace.commands":
                continue
            if entry.group == "editor" and not self.active(entry):
                # Keep disabled editor commands in the list for later status changes.
                editor = self.host.workbenches.get("editor")
                if not editor or not isValid(editor) or not editor.isVisible():
                    continue
            if entry.action is not None and isValid(entry.action):
                yield entry.action, entry.name, text("group." + entry.group, language)

    def conflict(self, changes):
        seen = {}
        for key, entry in self.items.items():
            seq = changes.get(key, entry.default)
            if not seq:
                continue
            if normalized(seq) != seq:
                return "settings.error.reserved", key
            if seq == "Ctrl+S" and key not in ("editor.save", "project.save"):
                # The firmware editor can be created later with its own native Save key.
                return "settings.error.reserved", key
            if seq in seen:
                other = self.items[seen[seq]]
                # New/Open/Save are disjoint project vs editor defaults.
                if not (seq == other.default == entry.default and
                        {other.group, entry.group} == {"project", "editor"}):
                    return "settings.error.conflict", (key, other.key)
            seen[seq] = key
        return None

    def apply(self, changes):
        self.overrides = changes
        ws = self.host.workspace
        for entry in self.items.values():
            action = entry.action
            if action is None or not isValid(action):
                continue
            seq = G.QKeySequence.fromString(self.current(entry.key), PORTABLE)
            if action in ws.project_shortcuts:
                ws.project_shortcuts[action] = seq
                if ws.mode != "layout" and not ws.code.isHidden():
                    seq = G.QKeySequence()
            action.setShortcut(seq)
        ws.board.tools.shortcuts()
