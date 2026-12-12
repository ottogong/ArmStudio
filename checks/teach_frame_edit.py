"""原生 Windows 私有桌面验证示教单帧微调及其生成的 F5 指令。"""
import argparse
import ctypes as ct
from ctypes import wintypes as wt
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import perf_counter
import traceback

HERE = Path(__file__).resolve()
ROOT = HERE.parents[1]
sys.path.insert(0,str(HERE.parent))  # Embedded python._pth does not add the script directory.


def await_condition(check, reason, seconds=18):
    """用正常 Qt 事件循环等工作线程，避免持续 QTest.qWait 占用 Python GIL。"""
    from PySide6 import QtCore as C
    if check():
        return
    loop = C.QEventLoop()
    poll = C.QTimer(interval=10)
    timeout = C.QTimer(interval=round(seconds*1000), singleShot=True)
    poll.timeout.connect(lambda: loop.quit() if check() else None)
    timeout.timeout.connect(loop.quit)
    poll.start()
    timeout.start()
    loop.exec()
    poll.stop()
    timeout.stop()
    assert check(), reason


def long_take(host, short_record):
    from math import radians
    from PySide6 import QtCore as C
    from PySide6.QtTest import QTest
    from studio.workbench_teach import TeachExportDialog
    session = host.session
    session.reset()
    log = session.teach.start()
    session.start()
    start = perf_counter()
    for i in range(60):
        session.set_target("J1", radians(36 if i % 2 else 30))
        session.set_target("J2", radians(84 if i % 3 else 95))
        session.advance(5000)
    session.pause()
    session.teach.stop()
    recorded = perf_counter()
    beats = []
    timer = C.QTimer(interval=15)
    timer.timeout.connect(lambda: beats.append(perf_counter()))
    timer.start()
    dialog = TeachExportDialog(host)
    dialog.resize(715, 480)
    dialog.show()
    panel = dialog.fit
    # 正在后台读长记录时，立即切回短记录，随后再加载长记录。
    dialog.load(short_record)
    await_condition(lambda: panel.preview is not None, "长记录读取中换源失败")
    assert panel.preview.take.source == short_record.name
    load_start = perf_counter()
    dialog.load(log)
    try:
        await_condition(panel.generate.isEnabled, "长记录未完成读取与提取", 40)
    except AssertionError as exc:
        raise AssertionError(f"{exc} · {dialog.message.text()} · {panel.summary.text()} · "
                             f"{panel.edit.status.text()} · {len(dialog.sections)} 段 · {len(beats)} Qt 回调") from exc
    base = panel.preview
    for endpoint in (0, len(base.keys)-1):
        panel.edit.frame.setValue(endpoint+1)
        assert panel.edit.time.isReadOnly() and not panel.edit.target.isReadOnly()
    loaded = perf_counter()
    assert base.take.source == log.name and len(base.take.raw) == 300001
    panel.edit.frame.setValue(len(base.keys)//2)
    panel.edit.target.setFocus()
    panel.edit.target.selectAll()
    QTest.keyClicks(panel.edit.target, "33.25")
    edit_start = perf_counter()
    panel.edit.apply_btn.click()
    await_condition(panel.generate.isEnabled, "长记录微调未完成")
    finish = perf_counter()
    assert panel.preview is not base and "已手动微调" in panel.preview.plan.origin
    cancel = Event()
    cancel.set()
    try:
        base.revise(panel.history.changes, cancel)
    except InterruptedError:
        pass
    else:
        raise AssertionError("长记录复算未响应取消")
    timer.stop()
    dialog.reject()
    assert len(beats) > 4
    return dict(physics_steps=len(base.take.raw)-1, dt_s=session.dt, sim_s=round(session.clock,6),
                record_s=recorded-start, jsonl_bytes=log.stat().st_size, keys=len(base.keys),
                load_fit_display_s=loaded-load_start, edit_display_s=finish-edit_start,
                timer_max_interval_s=max(b-a for a,b in zip(beats,beats[1:])),
                switched_during_read=True, cancelled=True)


def exercise(folder, project_name):
    sys.path.insert(0, str(ROOT))
    import numpy as np
    from PySide6 import QtCore as C, QtWidgets as W
    from PySide6.QtTest import QTest
    from teach_keyframes import record
    from studio.project import Project
    from studio.teach_keyframes_draft import DraftStorage
    from studio.ui import MainWindow
    from studio.workbench_teach import TeachExportDialog

    app = W.QApplication([])
    assert app.platformName() == "windows"
    project = Project.open(ROOT/"examples"/project_name).save_as(folder/"示教 练习")

    def host():
        window = MainWindow(project)
        window.show()
        window.physics_timer.stop()
        window.display_timer.stop()
        QTest.qWait(60)
        return window

    def opened(window):
        dialog = TeachExportDialog(window)
        dialog.resize(715, 480)
        dialog.show()
        await_condition(lambda: dialog.fit.preview is not None, "未载入示教段")
        return dialog, dialog.fit

    def enter(field, value):
        field.setFocus()
        field.selectAll()
        QTest.keyClicks(field, str(value))

    window = host()
    window.session.reset()
    log = record(window.session)
    fingerprint = sha256(log.read_bytes()).hexdigest()
    dialog, panel = opened(window)
    axis = "jaw" if project_name == "Arm500_R2" else "J2"
    unit = "mm" if axis == "jaw" else "°"
    panel.axis.setCurrentText(axis)
    panel.radius.setValue(20)
    panel.radius.setValue(36)
    await_condition(panel.generate.isEnabled, "不能提取")
    base = panel.preview
    ix = max(range(1, len(base.keys)-1), key=lambda i: min(base.keys[i+1]-base.keys[i], base.keys[i]-base.keys[i-1]))
    # 以图上的圆点选帧，核对键盘帧号框与时间同步。
    plot = panel.plot
    x = 80+(plot.width()-95)*base.keys[ix]/(len(base.take.raw)-1)
    QTest.mouseClick(plot, C.Qt.LeftButton, pos=C.QPoint(round(x), plot.height()//2))
    assert panel.selected == ix and panel.edit.frame.value() == ix+1
    dt = window.session.dt
    when = (base.keys[ix]+1.2)*dt
    value = 3.25 if axis == "jaw" else 96.25
    e = panel.edit
    enter(e.time, when)
    e.apply_btn.click()
    await_condition(panel.generate.isEnabled, "单改时刻未完成")
    assert panel.preview.plan.points[ix][1] == base.plan.points[ix][1]
    e.undo.click()
    await_condition(panel.generate.isEnabled, "单改时刻未撤销")
    enter(e.target, "NaN")
    e.apply_btn.click()
    assert "有限" in e.status.text() and not panel.generate.isEnabled() and not dialog.browse.isEnabled()
    enter(e.target, "90000")
    e.apply_btn.click()
    assert unit in e.status.text() and panel.preview is base
    enter(e.target, value)
    enter(e.time, base.keys[ix+1]*dt)
    e.apply_btn.click()
    assert "相邻" in e.status.text() and panel.preview is base
    enter(e.time, when)
    QTest.keyClick(e.time, C.Qt.Key_Return)
    await_condition(panel.generate.isEnabled, "应用没有重算")
    current = panel.preview
    assert current.keys[ix] == base.keys[ix]+1 and "已手动微调" in current.plan.origin
    assert current.plan.points[ix][1][axis] == (value/1000 if axis == "jaw" else value/(180/np.pi))
    assert not panel.radius.isEnabled()
    for j in current.plan.model["drives"]:
        if j != axis:
            assert current.plan.points[ix][1][j] == base.plan.points[ix][1][j]
    e.undo.click()
    await_condition(panel.generate.isEnabled, "撤销超时")
    np.testing.assert_array_equal(panel.preview.fitted, base.fitted)
    assert panel.radius.isEnabled()
    e.redo.click()
    await_condition(panel.generate.isEnabled, "重做超时")
    np.testing.assert_array_equal(panel.preview.fitted, current.fitted)
    e.restore.click()
    await_condition(panel.generate.isEnabled, "恢复自动提取超时")
    assert panel.radius.isEnabled() and panel.preview.plan.points == base.plan.points
    e.undo.click()
    await_condition(panel.generate.isEnabled, "撤销整组还原超时")
    np.testing.assert_array_equal(panel.preview.fitted, current.fitted)
    # 已应用和待确认输入都应在关闭重开后恢复。长度很大的原始数组不进偏好文件。
    enter(e.target, value+1)
    assert panel.typing and not panel.generate.isEnabled()
    dialog.reject()
    window.close()
    window = host()
    dialog, panel = opened(window)
    e = panel.edit
    assert panel.selected == ix and panel.axis.currentText() == axis and panel.radius.value() == 36
    assert panel.typing and not panel.generate.isEnabled() and float(e.target.text()) == value+1
    e.cancel_btn.click()
    assert panel.generate.isEnabled() and float(e.target.text()) == value
    np.testing.assert_array_equal(panel.preview.fitted, current.fitted)
    assert e.undo.isEnabled()
    panel.slider.setValue(panel.preview.keys[ix])
    assert unit in panel.readout.text()
    scroll = dialog.tabs.widget(0)
    scroll.ensureWidgetVisible(e.apply_btn, 8, 5)
    QTest.qWait(60)
    for control in (e.target, e.time, e.frame, e.apply_btn, e.undo):
        pos = control.mapTo(scroll.viewport(), C.QPoint())
        assert scroll.viewport().rect().contains(C.QRect(pos, control.size())), (control, pos)
    assert dialog.grab().save(str(folder/"teach.png"))
    # 先导入对照路点，再重开教学习作，直接生成 F5 入口。
    panel.send.click()
    waypoint = window.workbenches["waypoints"]
    assert waypoint.plan().points == current.plan.points
    assert waypoint.save_path(project.root/"motions/微调.waypoints.json")
    waypoint.close()
    editor = window.show_tool("editor")
    editor.project_sources.pin_current()
    earlier = editor.project_sources.fixed
    dialog, panel = opened(window)
    await_condition(panel.generate.isEnabled, "恢复微调超时")
    panel.generate.click()
    path = project.root/window.scripts.currentData()
    assert editor.path == path and editor.project_sources.fixed == path.relative_to(project.root).as_posix()
    assert editor.project_sources.fixed != earlier and "已手动微调" in path.read_text("utf8")
    names = list(current.plan.model["drives"])
    s = window.session
    s.reset()
    observed = []
    step = s.step
    def collect():
        step()
        joints = s.joints()
        observed.append([joints[n]["target"] for n in names])
    s.step = collect
    window.script_clock.setChecked(True)
    window.physics_timer.start()
    editor.window().activateWindow()
    editor.code.setFocus()
    await_condition(editor.code.hasFocus, "生成后没有编辑器焦点")
    QTest.keyClick(editor.code, C.Qt.Key_F5)
    await_condition(lambda: window.runner.active, "F5 没启动")
    await_condition(lambda: not window.runner.active, "F5 超时", 30)
    window.physics_timer.stop()
    last = json.loads(window.runner.last_record.read_bytes().splitlines()[-1])
    assert last["result"] == "脚本完成"
    lead = round(current.plan.points[0][0]/dt)
    target = np.asarray(observed[lead:])
    np.testing.assert_allclose(target, current.fitted[1:], rtol=0, atol=1e-10)
    col = names.index(axis)
    err = (target[:, col]-base.take.raw[1:, col])*(1000 if unit == "mm" else 180/np.pi)
    stats = current.stats[axis]
    np.testing.assert_allclose([abs(err).max(), np.sqrt(np.mean(err**2))], [stats["peak"], stats["rms"]], atol=1e-9, rtol=0)
    assert sha256(log.read_bytes()).hexdigest() == fingerprint
    report = dict(project=project_name, platform=app.platformName(), dpr=app.primaryScreen().devicePixelRatio(),
                  source="MuJoCo + software Jog/PadState", record_sha256=fingerprint, original_unchanged=True,
                  frame=ix+1, keys=len(base.keys), axis=axis, unit=unit, value=value,
                  from_s=base.keys[ix]*dt, requested_s=when, applied_s=current.keys[ix]*dt,
                  target_peak_before=base.stats[axis]["peak"], target_peak_after=stats["peak"],
                  target_rms_after=stats["rms"], f5_steps=len(observed),
                  f5_preview_max_SI=float(np.abs(target-current.fitted[1:]).max()),
                  draft_after_close=True, undo_redo=True, limits_nan_order_rejected=True,
                  time_only_keeps_all_SI_values=True, endpoint_times_fixed=True,
                  waypoint_matches=True, selected_F5=True, view_size=[dialog.width(),dialog.height()])
    # 模拟原先提取在后续算法版本中产生不同的帧，旧帧编号与数值都不能默默套用。
    storage = panel.storage
    key = panel.cache_key
    other_writer = DraftStorage(project)
    older = other_writer.read(key)
    draft = storage.read(key)
    draft["signature"] = "0"*64
    storage.write(key, draft)
    try:
        other_writer.write(key, older)
    except FileExistsError:
        pass
    else:
        raise AssertionError("已由其它窗口更新的草稿被覆盖")
    window.close()
    window = host()
    diag = TeachExportDialog(window)
    diag.show()
    await_condition(lambda: diag.fit.conflict, "未报告关键帧指纹冲突")
    assert not diag.fit.generate.isEnabled() and not diag.fit.send.isEnabled()
    assert "指纹" in diag.fit.summary.text()
    diag.fit.edit.restore.click()
    await_condition(diag.fit.generate.isEnabled, "冲突草稿不能重新提取")
    assert diag.fit.preview.plan.points == base.plan.points
    diag.reject()
    if axis != "jaw":
        report["long_take"] = long_take(window, log)
    window.close()
    report["stale_draft_requires_reset"] = True
    report["concurrent_reader_cannot_overwrite"] = True
    return report


def launch(folder, model, scale):
    from portable_gui_launcher import PrivateDesktop
    env = dict(os.environ, QT_QPA_PLATFORM="windows", QT_SCALE_FACTOR=str(scale),
               ARMSTUDIO_SETTINGS_DIR=str(folder/"settings"))
    with PrivateDesktop() as desktop:
        desktop.start(sys.executable, ["-B","-X","utf8",HERE,"--worker",folder,"--model",model], folder, env)
        assert desktop.kernel.WaitForSingleObject(desktop.proc, 150000) == 0, "私有桌面示教超时"
        code = wt.DWORD()
        desktop.kernel.GetExitCodeProcess(desktop.proc, ct.byref(code))
        desktop.kernel.CloseHandle(desktop.proc)
        desktop.proc = None
        text = (folder/"report.json").read_text("utf8")
        assert code.value == 0, text
        return json.loads(text)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--worker", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--model", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        destination = args.worker/"report.json"
        try:
            destination.write_text(json.dumps(exercise(args.worker,args.model), ensure_ascii=False), "utf8")
        except BaseException:
            destination.write_text(traceback.format_exc(), "utf8")
            raise
    else:
        records = []
        for model, scale in (("V2_J1_J2",1.5), ("Arm500_R2",2)):
            with TemporaryDirectory(prefix="示教微调 ") as temp:
                folder = Path(temp)
                records.append(launch(folder,model,scale))
                if args.report and scale == 1.5:
                    args.report.parent.mkdir(parents=True,exist_ok=True)
                    args.report.with_suffix(".png").write_bytes((folder/"teach.png").read_bytes())
        result = json.dumps(records, ensure_ascii=False, indent=2)
        if args.report:
            args.report.write_text(result+"\n", "utf8")
        print(result)
