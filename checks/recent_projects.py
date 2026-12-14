"""隔离本机设置，在多个独立进程中启动 main.py，并在实际 Qt 事件循环里操作窗口。"""
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
from tempfile import TemporaryDirectory
import traceback
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
PERSONAL = "个人实验 · 两轴手柄"
MOVED = "搬家后的工程"
OTHER = "另一个项目"
BENCH = ROOT / "examples/bench"


def child(tmp, case, project):
    from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
    from PySide6.QtTest import QTest
    from studio.ui import MainWindow

    app_exec = W.QApplication.exec
    failure = []
    def inspect():
        try:
            host = next(w for w in W.QApplication.topLevelWidgets() if isinstance(w, MainWindow))
            app = W.QApplication.instance()
            fontfile = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts/msyh.ttc"
            if fontfile.is_file():
                font_id = G.QFontDatabase.addApplicationFont(str(fontfile))
                fonts = G.QFontDatabase.applicationFontFamilies(font_id)
                if fonts:
                    app.setFont(G.QFont(fonts[0], 9))
            host.resize(475, 398)
            host.activateWindow()
            QTest.qWait(100)
            menu = host.recent_menu
            project_menu = menu.parentWidget()
            K = C.Qt.Key
            files = lambda: [Path(row["file"]).parent.name for row in host.recent.data["recent"]]
            info = {"case":case, "argv":bool(project), "startup":host.project.root.name,
                    "restore":host.recent.data["restore"], "recent_before":files(), "pid":os.getpid()}
            def open_menu():
                host.raise_()
                host.activateWindow()
                host.menuBar().setFocus()
                QTest.qWait(40)
                QTest.keyClick(host, K.Key_P, C.Qt.KeyboardModifier.AltModifier)
                assert project_menu.isVisible(), ("Alt+P 未打开项目菜单", app.activeWindow(), app.activePopupWidget())
                QTest.keyClick(project_menu, K.Key_R)
                QTest.qWait(25)
                assert menu.isVisible(), "R 未打开最近工程"
            def dismiss_menu():
                QTest.keyClick(menu, K.Key_Escape)
                QTest.keyClick(project_menu, K.Key_Escape)
            def pick(index):
                open_menu()
                QTest.keyClick(menu, getattr(K, "Key_" + str(index)))
            def on_box(text, choice):
                def respond():
                    box = app.activeModalWidget()
                    if not isinstance(box, W.QMessageBox):
                        C.QTimer.singleShot(5, respond)
                        return
                    assert text in box.windowTitle()
                    if choice == "cancel":
                        QTest.keyClick(box, K.Key_Escape)
                    elif choice == "discard":
                        box.button(W.QMessageBox.StandardButton.Discard).click()
                    else:
                        next(b for b in box.buttons() if choice in b.text()).click()
                C.QTimer.singleShot(5, respond)
            if case in ("first", "moved", "disabled", "corrupt"):
                assert host.project.root == host.recent.profile/"workplanes/工作平面"
                assert [o["kind"] for o in host.project.data["scene"]] == ["table"]
                assert not host.session.joints()
            if case == "first":
                assert not files() and not info["restore"]
                assert host.findChild(G.QAction, "action_examples").isEnabled()
                with patch.object(W.QFileDialog, "getExistingDirectory", return_value=str(tmp/PERSONAL)):
                    host.findChild(G.QAction, "action_save_as").trigger()
                assert files() == [PERSONAL]
                open_menu()
                QTest.keyClick(menu, K.Key_L)
                assert host.recent.data["restore"]
            elif case == "resume":
                assert host.project.root == tmp/PERSONAL
                assert not host.runner.active and host.session.clock == 0
                with patch.object(W.QFileDialog, "getOpenFileName", return_value=(str(tmp/OTHER/"project.json"), "")):
                    host.findChild(G.QAction, "action_open").trigger()
                assert files() == [OTHER,PERSONAL]
                editor = host.show_tool("editor")
                editor.code.insertPlainText("# 草稿应留在这里\n")
                editor.code.setFocus()
                broken = tmp/"损坏的工程"/"project.json"
                broken.parent.mkdir()
                broken.write_text("{", encoding="utf8")
                try:
                    host.open_project(broken)
                    raise AssertionError("损坏的工程被打开")
                except ValueError:
                    pass
                assert editor.code.document().isModified() and editor.isVisible()
                info["invalid_project_kept_editor"] = True
                on_box("未保存", "cancel")
                pick(2)
                assert host.project.root == tmp/OTHER and files() == [OTHER,PERSONAL]
                assert editor.code.document().isModified() and "草稿应留在这里" in editor.code.toPlainText()
                assert editor.isVisible()
                info["dirty_switch_cancelled"] = True
                on_box("未保存", "discard")
                pick(2)
                assert host.project.root == tmp/PERSONAL and files() == [PERSONAL,OTHER]
                open_menu()
                QTest.qWait(70)
                assert host.devicePixelRatioF() == 1.5 and menu.width() <= host.width()
                assert menu.actionGeometry(menu.actions()[0]).width() <= menu.width()
                assert menu.actions()[0].toolTip() == str(tmp/PERSONAL/"project.json")
                screen = host.screen()
                rect = host.frameGeometry().united(menu.frameGeometry()).united(project_menu.frameGeometry())
                rect = rect.intersected(screen.geometry())
                shot = screen.grabWindow(0, rect.x(), rect.y(), rect.width(), rect.height())
                assert not shot.isNull() and shot.save(str(ROOT/"evidence/recent-projects-menu.png"))
                info.update(menu_width=menu.width(), window_width=host.width(), scale=host.devicePixelRatioF())
                dismiss_menu()
            elif case == "explicit":
                assert host.project.root == host.recent.profile/"example-projects/xy_obstacle" and files() == [PERSONAL,OTHER]
                # Explicit example refs stay relative to the installed application.
                assert host.recent.data["last"] == "examples/xy_obstacle/project.json"
                pick(1)
                assert host.project.root == tmp/PERSONAL
            elif case == "moved":
                assert "未能恢复" in host.statusBar().currentMessage()
                on_box("无法打开", "重新定位")
                with patch.object(W.QFileDialog, "getOpenFileName", return_value=(str(tmp/MOVED/"project.json"), "")):
                    pick(1)
                assert host.project.root == tmp/MOVED and files() == [MOVED,OTHER]
            elif case == "reopened":
                assert host.project.root == tmp/MOVED and files() == [MOVED,OTHER]
                on_box("无法打开", "移除")
                pick(2)
                assert files() == [MOVED] and host.project.root == tmp/MOVED
                open_menu()
                QTest.keyClick(menu, K.Key_L)
                assert not host.recent.data["restore"]
            elif case == "disabled":
                assert files() == [MOVED]
            elif case == "corrupt":
                assert not files() and not info["restore"]
                assert "无法读取" in host.statusBar().currentMessage()
            info["recent_after"] = files()
            assert host.close()
            (tmp/(case+".json")).write_text(json.dumps(info,ensure_ascii=False),encoding="utf8")
        except Exception:
            failure.append(traceback.format_exc())
        W.QApplication.instance().exit(1 if failure else 0)

    def scheduled_exec():
        C.QTimer.singleShot(40, inspect)
        return app_exec()
    W.QApplication.exec = staticmethod(scheduled_exec)
    sys.argv = [str(ROOT/"main.py"), *([project] if project else [])]
    try:
        runpy.run_path(sys.argv[0], run_name="__main__")
    finally:
        if failure:
            print(failure[0], file=sys.stderr)


def main():
    from studio.project import Project
    with TemporaryDirectory() as t:
        tmp = Path(t)
        env = dict(os.environ, ARMSTUDIO_SETTINGS_DIR=str(tmp/"独立设置"), QT_SCALE_FACTOR="1.5",
                   QT_QPA_PLATFORM="offscreen", PYTHONUTF8="1")
        Project.open(BENCH).save_as(tmp/OTHER)
        records = []
        for case in ("first","resume","explicit","moved","reopened","disabled","corrupt"):
            if case == "moved":
                (tmp/PERSONAL).rename(tmp/MOVED)
            elif case == "reopened":
                (tmp/OTHER/"project.json").unlink()
            elif case == "corrupt":
                (tmp/"独立设置/startup.json").write_bytes(b"{broken")
            args = [sys.executable, "-X", "utf8", str(Path(__file__).resolve()), t, case]
            if case == "explicit":
                args.append(str(ROOT/"examples/xy_obstacle/project.json"))
            result = subprocess.run(args, cwd=ROOT, env=env, capture_output=True, timeout=90)
            if result.returncode:
                raise AssertionError(case + "\n" + result.stderr.decode("utf8",errors="replace"))
            records.append(json.loads((tmp/(case+".json")).read_text("utf8")))
        assert len({r["pid"] for r in records}) == len(records)
        evidence = {"entry":"main.py", "independent_profiles":1, "actual_process_starts":len(records),
                    "settings":"isolated temporary directory", "results":records}
        (ROOT/"evidence/recent-projects.json").write_text(json.dumps(evidence,indent=2,ensure_ascii=False)+"\n",encoding="utf8")
        print(json.dumps(evidence,ensure_ascii=True))


if __name__ == "__main__":
    if len(sys.argv)>1:
        child(Path(sys.argv[1]), sys.argv[2], sys.argv[3] if len(sys.argv)>3 else None)
    else:
        main()
