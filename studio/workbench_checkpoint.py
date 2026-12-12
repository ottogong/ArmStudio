"""保存完整现场，预检后在同一工程的暂停工作区切换到选中的快照。"""
from datetime import datetime
from pathlib import Path

from PySide6 import QtWidgets as W

from .checkpoint import capture, open_checkpoint
from .project import atomic_write


FILTER = "ArmStudio 动力学现场 (*.armstate)"


def save_dialog(host):
    current_time = host.session.clock
    contents = capture(host.session)
    folder = host.project.root / "checkpoints"
    folder.mkdir(exist_ok=True)
    label = datetime.now().strftime("%Y%m%d-%H%M%S")
    default = folder / f"{label}_{current_time:.3f}s.armstate"
    file,_ = W.QFileDialog.getSaveFileName(host,"保存动力学现场",str(default),FILTER)
    if file:
        path = Path(file)
        if not path.suffix:
            path=path.with_suffix(".armstate")
        atomic_write(path,contents)
        host.log(f"现场已保存 · {current_time:.3f} s · {path}")
        return path


def _check_idle(host):
    session=host.session
    if host.runner.active:
        raise ValueError("请先结束当前 Python 程序，再恢复动力学现场")
    instruments=host.workbenches.get("instruments")
    if session.teach.active or session._recording or (instruments and instruments.recording):
        raise ValueError("请先结束当前的示教或相机录像，再恢复现场")
    planner=host.workbenches.get("planning")
    if planner and (planner.worker or planner.shadow_job or planner.execution and not planner.execution.done):
        raise ValueError("请先结束路径试算或执行，再恢复现场")
    pad=host.workbenches.get("gamepad")
    if pad and pad.jog.phase!="off":
        raise ValueError("请先解除手柄控制，再恢复现场")
    if session.status=="running":
        raise ValueError("请先暂停仿真，再选择要恢复的现场")
    if host.placement.active:
        raise ValueError("请先完成场景摆放，再恢复动力学现场")


def restore_dialog(host):
    _check_idle(host)
    folder=host.project.root/"checkpoints"
    file,_=W.QFileDialog.getOpenFileName(host,"恢复动力学现场",str(folder if folder.exists() else host.project.root),FILTER)
    if file:
        return restore_path(host,file)


def restore_path(host, file):
    _check_idle(host)
    candidate=open_checkpoint(host.session,file)
    try:
        q=candidate.joints()
        moving=candidate.trajectory_active
        text=(f"将暂停在 {candidate.clock:.3f} s · {len(q)} 个关节。\n"
              +("保存的轨迹会在点击“开始”后继续。" if moving else "可单步检查，或按 F5 从这里运行自己的程序。")
              +f"\n\n替换当前 {host.session.clock:.3f} s 的仿真现场？")
        if W.QMessageBox.question(host,"恢复动力学现场",text,
                W.QMessageBox.StandardButton.Yes|W.QMessageBox.StandardButton.Cancel,
                W.QMessageBox.StandardButton.Cancel)!=W.QMessageBox.StandardButton.Yes:
            return False
        _check_idle(host)
        # Replacing the session invalidates tools that still own an old trajectory.
        host._switch(candidate.project, candidate, keep_view=True, placement=True)
        candidate=None
        instruments=host.workbenches.get("instruments")
        if instruments:
            instruments.refresh_devices()
        host._transport_paused=True
        host.viewport.dirty=True
        host.log(f"已恢复动力学现场 · {host.session.clock:.3f} s · {Path(file).name}")
        return True
    finally:
        if candidate is not None and host.session is not candidate:
            candidate.close()
