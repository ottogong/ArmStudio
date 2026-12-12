"""独立 Windows 桌面检查小屏编辑、隐藏页快捷键、保存、断点、标准输入和错误定位。"""
import argparse
import ctypes as ct
from ctypes import wintypes as wt
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic
import traceback

HERE = Path(__file__).resolve()


def exercise(root, folder):
    sys.path.insert(0, str(root))
    from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
    from PySide6.QtTest import QTest
    from studio.project import Project
    from studio.ui import MainWindow

    def until(check, reason):
        end = monotonic() + 12
        while not check():
            if monotonic() > end:
                raise AssertionError(reason)
            QTest.qWait(20)

    app = W.QApplication([])
    assert app.platformName() == "windows"
    app.styleHints().setColorScheme(C.Qt.ColorScheme.Dark)
    project = Project.open(root/"examples/V2_J1_J2").save_as(folder/"个人 练习")
    original = project.root/project.data["scripts"][0]
    pristine = original.read_bytes()
    script = project.root/"scripts/练习.py"
    before = ('start = 0.5\nangle = start + 0.1\nname = input("名称")\n'
              'arm.set_target("J1", angle)\narm.wait(0.12)\nprint("完成", name, angle)\n\n'
              + "".join(f"# 第 {i} 行\n" for i in range(8, 33)))
    script.write_text(before, encoding="utf8")
    project.data["scripts"].insert(0, "scripts/练习.py")
    project.save()
    manifest = (project.root/"project.json").read_bytes()
    host = MainWindow(project)
    host.resize(900, 440)
    host.show()
    host.activateWindow()
    host.script_clock.setChecked(True)
    editor = host.show_tool("editor")
    assert editor.path == script and editor.isWindow()
    editor.resize(610, 390)
    until(lambda: editor.layout_tools.compact, "独立编辑器没有收起")
    editor.resize(610, 445)
    until(lambda: not editor.layout_tools.compact and editor.menuBar().isVisible(), "独立窗口放大后没有恢复")
    layout = host.workspace
    layout.select("program")
    pad = host.show_tool("gamepad", dock=True)
    host.activateWindow()
    code = editor.code
    code.setFocus()
    tools = editor.layout_tools
    K, M = C.Qt.Key, C.Qt.KeyboardModifier
    key = QTest.keyClick
    until(lambda: layout.embedded(editor) and code.hasFocus(), "未复用独立编辑器")
    assert editor.output.palette().color(G.QPalette.Base).lightness() > 210

    def measurements():
        QTest.qWait(130)
        viewport = code.viewport()
        lines = 0
        block = code.firstVisibleBlock()
        while block.isValid():
            rect = code.cursorRect(G.QTextCursor(block))
            if rect.top() >= viewport.height():
                break
            if rect.top() >= 0 and rect.bottom() < viewport.height():
                lines += 1
            block = block.next()
        return dict(complete_lines=lines, viewport_px=viewport.size().toTuple(),
                    output_visible=editor.output.isVisible(), compact=tools.compact)

    samples = {}
    for width, height in ((900,440), (936,461), (925,490)):
        host.resize(width, height)
        item = samples[f"{width}x{height}"] = measurements()
        assert item["complete_lines"] >= 7 and item["output_visible"] and item["compact"], item
        assert pad.keyboard.visibleRegion().boundingRect().size() == pad.keyboard.size()
    host.resize(900,440)
    modes = {act.data():act for act in tools.modes.actions()}
    modes["full"].trigger()
    samples["full"] = measurements()
    assert editor.menuBar().isVisible() and layout.code_header.isVisible()
    modes["auto"].trigger()
    assert not layout.code_header.isVisible()
    QTest.mouseClick(tools.output, C.Qt.LeftButton)
    samples["no_output"] = measurements()
    assert not samples["no_output"]["output_visible"]
    assert samples["no_output"]["complete_lines"] > samples["900x440"]["complete_lines"]
    assert samples["900x440"]["complete_lines"] >= samples["full"]["complete_lines"] + 3
    host.resize(900, 574)
    QTest.qWait(130)
    # 200% 的 1080p 屏幕在 Win32 下无法将客户区拉到 574。
    assert tools.compact == (host.height() < 550) and editor.menuBar().isVisible() != tools.compact
    host.resize(900, 440)
    until(lambda: tools.compact and tools.button.isVisible(), "未恢复自动精简布局")
    assert editor.actions["runtime"] in tools.menu.actions()
    editor.actions["runtime"].trigger()
    dialog = next(w for w in app.topLevelWidgets() if w.windowTitle()=="当前 Python 运行环境")
    assert dialog.isVisible()
    dialog.close()
    host.activateWindow()
    code.setFocus()
    QTest.qWait(100)
    api = []
    def close_api():
        window = app.activeModalWidget()
        if window:
            api.append((window.windowTitle(), window.frameGeometry().height()))
            window.reject()
    C.QTimer.singleShot(150,close_api)
    key(code,K.Key_F1)
    assert api and api[0][0]=="工程 Python 接口" and api[0][1] <= host.screen().availableGeometry().height()
    host.activateWindow()
    code.setFocus()
    QTest.qWait(120)
    code.appendPlainText("# 未保存的修改")
    dirty = code.toPlainText()
    assert "*" in editor.project_sources.browse.text()

    def save_command():
        key(app.focusWidget(), K.Key_K, M.ControlModifier)
        until(lambda: layout.finder and layout.finder.isVisible(), "未打开命令搜索")
        finder = layout.finder
        finder.query.setText("保存")
        return finder.results.currentItem().data(0, C.Qt.UserRole).objectName()

    pos = code.textCursor().position()
    assert save_command() == "editor_save"
    key(layout.finder.query, K.Key_Escape)
    until(code.hasFocus, "退出搜索后焦点未恢复")
    assert code.textCursor().position() == pos and code.toPlainText() == dirty
    layout.pages.setCurrentIndex(layout.pages.findData("view"))
    layout.pages.setFocus()
    QTest.qWait(60)
    for k, mod in ((K.Key_F5,M.NoModifier),(K.Key_F9,M.NoModifier),(K.Key_S,M.ControlModifier)):
        key(layout.pages,k,mod)
    assert not host.runner.active and not editor.breakpoints() and not editor.isVisible()
    assert script.read_text("utf8") == before and code.document().isModified()
    assert save_command() == "action_save"
    key(layout.finder.query,K.Key_Escape)
    QTest.qWait(90)
    layout.pages.setCurrentIndex(layout.pages.findData("code"))
    until(code.hasFocus, "回到源码页，键盘留在了页面按钮")
    assert save_command() == "editor_save"
    key(layout.finder.query,K.Key_Return)
    until(lambda: not code.document().isModified(), "命令未保存当前脚本")
    assert script.read_text("utf8") == dirty
    code.setTextCursor(G.QTextCursor(code.document().findBlockByNumber(1)))
    key(code,K.Key_F9)
    assert editor.breakpoints() == [2]
    key(code,K.Key_F5)
    until(lambda: code.paused_line == 2, "未在第二行暂停")
    assert editor.debug_panel.isVisible() and editor.output.isVisible()
    assert "start = 0.5" in editor.debug_vars.toPlainText()
    key(code,K.Key_F10)
    until(lambda: code.paused_line == 3, "未单步到输入行")
    tools.output.click()
    assert not editor.output.isVisible()
    key(code,K.Key_F5)
    field = editor.script_input.field
    until(lambda: field.isVisible() and field.hasFocus(), "读标准输入时未恢复输出和焦点")
    field.setText("中文测试")
    key(field,K.Key_Return)
    until(lambda: not host.runner.active, "未结束输入")
    assert "完成 中文测试 0.6" in editor.output.toPlainText()
    target = host.session.joints()["J1"]["target"]
    assert abs(target - .6) < 1e-8
    editor.set_breakpoints([])
    editor.statusBar().clearMessage()
    code.moveCursor(G.QTextCursor.Start)
    code.setFocus()
    QTest.qWait(200)
    tail = editor.output.verticalScrollBar()
    assert tail.maximum() > 0 and tail.value() == tail.maximum()
    assert host.grab().save(str(folder/"editor.png"))
    tail.setValue(0)
    editor.observe_log("继续记录")
    assert tail.value() == 0
    tail.setValue(tail.maximum())

    # 放大画面、调用栈和局部变量的最小高度之和超过可用区域，滚动后应能看到完整图像。
    code.setPlainText('def capture():\n    image = arm.capture("overhead")\n    print(image["time"])\ncapture()')
    editor.set_breakpoints([3])
    key(code,K.Key_F5)
    until(lambda: code.paused_line == 3 and editor.preview.isVisible(), "未捕获断点图像")
    QTest.qWait(120)
    canvas = editor.preview.canvas
    assert editor.sources.frames.isVisible() and canvas.original is not None
    editor.debug_scroll.ensureWidgetVisible(canvas, 0, 0)
    def image_visible():
        viewport = editor.debug_scroll.viewport()
        return viewport.rect().contains(C.QRect(canvas.mapTo(viewport,C.QPoint()),canvas.size()))
    QTest.qWait(80)
    assert image_visible(), (canvas.mapTo(editor.debug_scroll.viewport(),C.QPoint()), canvas.size(),
                             editor.debug_scroll.viewport().size(), editor.debug_panel.geometry())
    preview_height = canvas.height()
    assert preview_height >= 55
    key(code,K.Key_F5)
    until(lambda: not host.runner.active, "未结束图像调试")
    editor.set_breakpoints([])
    code.setPlainText('import time\ntime.sleep(.15)\nraise ValueError("检查定位")')
    key(code,K.Key_F5)
    until(lambda: host.runner.active, "未开始错误测试")
    tools.output.click()
    until(lambda: not host.runner.active and editor.errors.isVisible(), "未展开异常位置")
    assert editor.output.isVisible() and "ValueError: 检查定位" in editor.output.toPlainText()
    assert editor.errors.located and editor.code.textCursor().blockNumber()==2
    assert host.close()
    assert original.read_bytes() == pristine and (project.root/"project.json").read_bytes() == manifest
    return dict(scale=app.primaryScreen().devicePixelRatio(), platform=app.platformName(), samples=samples,
                api_dialog_height=api[0][1], environment_visible=True, hidden_shortcuts_inactive=True,
                command_save_script=True, breakpoint_lines=[2,3], input_restored=True, j1_target_rad=target,
                error_line=3, full_debug_image_height=preview_height, console_follow=True,
                original_source_and_manifest_unchanged=True)


def launch(root, folder, scale):
    sys.path.insert(0, str(HERE.parent))
    from portable_gui_launcher import PrivateDesktop
    env = dict(os.environ, QT_QPA_PLATFORM="windows:darkmode=2", QT_SCALE_FACTOR=str(scale),
               ARMSTUDIO_SETTINGS_DIR=str(folder/"settings"))
    with PrivateDesktop() as desk:
        desk.start(sys.executable, ["-B", "-X", "utf8", HERE, "--app-root",root,"--worker",folder],folder,env)
        assert desk.kernel.WaitForSingleObject(desk.proc, 45000)==0, "编辑器测试超时"
        code = wt.DWORD()
        desk.kernel.GetExitCodeProcess(desk.proc, ct.byref(code))
        desk.kernel.CloseHandle(desk.proc)
        desk.proc = None
        text = (folder/"report.json").read_text("utf8")
        assert code.value == 0, text
        return json.loads(text)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app-root",type=Path,default=HERE.parents[1])
    parser.add_argument("--worker",type=Path,help=argparse.SUPPRESS)
    parser.add_argument("--report",type=Path,help="写入统计结果和同名 PNG")
    args = parser.parse_args()
    root = args.app_root.resolve()
    if args.worker:
        path = args.worker/"report.json"
        try:
            path.write_text(json.dumps(exercise(root,args.worker),ensure_ascii=False),encoding="utf8")
        except Exception:
            path.write_text(traceback.format_exc(), encoding="utf8")
            raise
    else:
        reports = []
        for scale in (1.5,2):
            with TemporaryDirectory(prefix="编辑器 高缩放 ") as temp:
                reports.append(launch(root,Path(temp),scale))
                if args.report and scale == 2:
                    args.report.parent.mkdir(parents=True,exist_ok=True)
                    args.report.with_suffix(".png").write_bytes((Path(temp)/"editor.png").read_bytes())
        output = json.dumps(reports,indent=2,ensure_ascii=False)
        if args.report:
            args.report.write_text(output+"\n",encoding="utf8")
        print(output)
