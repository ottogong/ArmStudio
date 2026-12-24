"""Presentation-only styling for the workspace, editor and plots."""
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .interface_resources import theme


def stylesheet(name):
    return """
    QWidget {{ font-family: {font}; font-size: {size}px; color: {foreground};
               selection-color: white; selection-background-color: {primary}; }}
    QMainWindow, QWidget#workspace, QDialog, QDockWidget, QStatusBar, QMenuBar, QToolBar,
    QTabWidget::pane, QScrollArea, QSplitter::handle {{ background: {background}; }}
    QToolBar, QMenuBar {{ border: none; border-bottom: 1px solid {border}; }}
    QStatusBar {{ border-top: 1px solid {border}; }}
    QToolBar {{ spacing: {spacing}px; padding: {spacing}px; }}
    QMenuBar::item {{ padding: 4px 9px; }}
    QMenu, QFrame#panel, QFrame#workspaceArea, QPlainTextEdit, QTextEdit, QAbstractSpinBox,
    QLineEdit, QComboBox, QListView, QTreeView, QTableView {{
        background: {surface}; alternate-background-color: {background};
        border: 1px solid {border}; gridline-color: {border}; }}
    QMenuBar::item:selected, QMenu::item:selected, QTreeWidget::item:selected,
    QToolButton:checked, QToolButton:pressed, QPushButton:pressed, QPushButton:checked {{
        background: {selected}; border-color: {accent}; color: {highlight}; }}
    QToolButton {{ padding: 4px 8px; border: 1px solid transparent; border-radius: {radius}px; }}
    QPushButton, QTabBar::tab, QHeaderView::section, QDockWidget::title, QFrame#areaHeader {{
        padding: 5px 9px; background: {button}; border: 1px solid {border}; border-radius: {radius}px; }}
    QFrame#areaHeader {{ padding: 0; }}
    QFrame#areaHeader QToolButton {{ padding: 3px; }}
    QFrame#areaHeader QToolButton#areaKind {{ color: {highlight}; font-weight: 600; padding: 3px 14px 3px 6px; }}
    QToolButton:hover, QPushButton:hover, QTabBar::tab:hover {{ background: {hover}; border-color: {accent}; }}
    QLabel#heading {{ font-size: 14px; font-weight: 600; }}
    QLabel#muted {{ color: {muted}; font-size: 12px; }}
    QLabel#brand {{ font-size: 20px; color: {highlight}; font-weight: 700; padding: 0px 10px 0px 3px; }}
    QSplitter::handle, QMainWindow::separator {{ width: 5px; height: 5px; }}
    QSplitter::handle:hover, QMainWindow::separator:hover {{ background: {accent}; }}
    QLineEdit, QComboBox {{ border-radius: {radius}px; padding: {spacing}px; }}
    QDoubleSpinBox, QSpinBox {{ min-height: 24px; }}
    QLineEdit:focus, QComboBox:focus, QPushButton:focus, QToolButton:focus {{ border-color: {accent}; }}
    QPushButton:disabled, QToolButton:disabled, QComboBox:disabled, QLineEdit:disabled,
    QMenu::item:disabled {{ color: {muted}; background: {background}; border-color: {border}; }}
    QPushButton#sendGoal:enabled, QPushButton#runScript:enabled, QPushButton#moveTip:enabled,
    QPushButton#armPad:enabled {{ background: {primary}; color: white; border-color: {primary}; }}
    QTreeWidget {{ border: none; outline: none; }}
    QTreeWidget::item {{ padding: 4px 0px; }}
    QPlainTextEdit#console {{ font-family: {editor_font}; font-size: 12px; }}
    QTabBar::tab:selected {{ background: {surface}; color: {highlight}; border-top: 2px solid {accent}; }}
    QToolButton#newExperiment {{ background: {selected}; color: {highlight}; font-weight: 600; }}
    """.format(**theme(name))


def apply_theme(host, name):
    tokens = theme(name)
    scheme = C.Qt.ColorScheme.Dark if name == "dark" else C.Qt.ColorScheme.Light
    W.QApplication.styleHints().setColorScheme(scheme)
    host.setProperty("uiTheme", name)
    host.setStyleSheet(stylesheet(name))
    for key, icon in tokens["icons"].items():
        action = host.findChild(G.QAction, "action_" + key)
        if action is not None:
            image = host.style().standardIcon(getattr(W.QStyle.StandardPixmap, icon))
            if name == "dark":
                pixmap = image.pixmap(32, 32)
                with G.QPainter(pixmap) as painter:
                    painter.setCompositionMode(G.QPainter.CompositionMode.CompositionMode_SourceIn)
                    painter.fillRect(pixmap.rect(), G.QColor(tokens["foreground"]))
                image = G.QIcon(pixmap)
            action.setIcon(image)


def widget_theme(widget):
    while widget:
        name = widget.property("uiTheme")
        if name:
            return theme(name)
        widget = widget.parentWidget()
    return theme()
