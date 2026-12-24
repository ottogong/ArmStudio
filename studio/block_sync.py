"""把同一张已确认的 Pocket 3 桌面快照应用到当前暂停的工作台，不写项目文件。"""
from copy import deepcopy
import json
from math import isfinite, radians
import re

import mujoco as mj
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .control import Session
from .desk_frame import DEPTH_MM, OPPOSITE_EDGE, edge_label, read_edge
from .project import Project
from .scene import make_object


_COLORS = {"R": [.9, .065, .04, 1], "G": [.04, .72, .16, 1], "B": [.04, .2, .94, 1]}
_TAG = "pocket3_block_v1"
_LEGACY = {
    f"Pocket 3 · {source}桌面":
        f"{source}，8、9 号中点为名义原点。方块边长按 50 mm，质量、摩擦和相机为仿真假设。未验证实物 J1 外参、接触和位置精度。"
    for source in ("USB 实拍", "无线实拍", "历史单帧")
}


def _owned(obj, legacy):
    if obj["kind"] != "block":
        return False
    name = obj["name"]
    if obj.get(_TAG) == name:
        return True
    if not legacy or not re.fullmatch(r"[RGB][1-9][0-9]*", name):
        return False
    # 老版导出没有来源标记。仅迁移工程签名与方块完整规格同时吻合的对象。
    template = make_object(name, "block")
    template.update(rgba=_COLORS[name[0]], pos=[*obj["pos"][:2], .025],
                    euler=[0., 0., obj["euler"][2]])
    return obj == template


def _blocks(rows, used, *, rotate=False):
    if not isinstance(rows, (list, tuple)) or not rows:
        raise ValueError("没有可同步的已确认方块")
    result, seen = [], set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("方块数据格式错误")
        number, color = row.get("id"), row.get("color")
        if type(number) is not int or number < 0 or number in seen:
            raise ValueError("方块编号必须是不重复的非负整数")
        if type(color) is not str or color not in _COLORS:
            raise ValueError("只接受红、绿、蓝三色方块")
        seen.add(number)
        xyz = [row.get(k) for k in ("x_mm", "y_mm", "theta_deg")]
        try:
            valid = all(type(v) in (int, float) and isfinite(v) for v in xyz)
        except OverflowError:
            valid = False
        if not valid:
            raise ValueError("方块坐标及朝向必须为有限数值")
        x, y, angle = xyz
        if max(abs(x), abs(y)) / 1000 >= mj.mjMAXVAL:
            raise ValueError("方块坐标超出仿真引擎范围")
        if rotate:
            # 绕工作区中心转半圈。正方块的方向按 90° 等价，保持原角度。
            x, y = -x, DEPTH_MM - y
        name = f"{color}{number}"
        while name in used:
            name = "P3_" + name
        used.add(name)
        # 仅引入白名单字段，禁止由外部输入指定物理参数、资源或名字。
        obj = make_object(name, "block")
        obj[_TAG] = name
        obj["pos"] = [x/1000, y/1000, .025]
        obj["euler"][2] = radians(angle)
        obj["rgba"] = _COLORS[color].copy()
        result.append(obj)
    return result


def _idle(w):
    if C.QThread.currentThread() != w.thread():
        raise RuntimeError("请在工作台主线程同步方块")
    reason = w.placement.blocked() or w.tip_drag.busy()
    if reason:
        raise RuntimeError(reason)
    if w.placement.applying or w.session.board_feed is not None:
        raise RuntimeError("请先结束摆放修改或关闭板载编码器共享")
    if w.placement.form_dirty():
        raise RuntimeError("请先处理属性面板中尚未应用的修改")
    if (w.tip_drag.dragging or w.tip_drag.preview is not None or w.tip_drag.trial.owner
            or w.session.recording_reference() or w.session._live_jog is not None):
        raise RuntimeError("请先结束末端预览、试走、录像或点动")
    planner = w.workbenches.get("planning")
    if planner and (planner.worker or planner.shadow_job or planner.execution and not planner.execution.done):
        raise RuntimeError("请先结束路径搜索、试走或执行")
    assembly = w.workbenches.get("assembly")
    if assembly is not None and assembly.isVisible():
        raise RuntimeError("请先关闭模型观察窗口")


def _block_states(engine):
    """自由关节没有名字，按对象名复制，不能假定新旧模型里的下标相同。"""
    states = {}
    for name, body in engine._objects.items():
        index = engine.model.body_jntadr[body]
        if index >= 0:
            joint = engine.data.joint(index)
            states[name] = (joint.qpos.copy(), joint.qvel.copy(), joint.qfrc_applied.copy(),
                            engine.data.xfrc_applied[body].copy())
    return states


def _carry(old, new, states):
    a, b = old.engine, new.engine
    def assets(engine):
        files = {k: v for k, v in engine._recording_files.items() if k.startswith("source/")}
        manifest = json.loads(files.pop("source/project.json"))
        del manifest["scene"]
        return files, manifest
    if a._joints != b._joints or a.drive_config != b.drive_config or assets(a) != assets(b):
        raise RuntimeError("已加载的机械臂或传动与工程不一致，请先核对现场")
    src, dst = a.data, b.data
    dst.time = src.time
    for field in ("act", "ctrl", "history", "mocap_pos", "mocap_quat", "eq_active", "userdata", "plugin_state"):
        getattr(dst, field)[:] = getattr(src, field)
    # 机器人在所有场景对象之前编译，关节及执行器下标已经核对。
    robot_bodies = min(a._objects.values(), default=a.model.nbody)
    dst.xfrc_applied[:robot_bodies] = src.xfrc_applied[:robot_bodies]
    for key in a._joints:
        source, target = src.joint(key), dst.joint(key)
        for field in ("qpos", "qvel", "qfrc_applied"):
            getattr(target, field)[:] = getattr(source, field)
    for name, (q, v, effort, force) in states.items():
        body = b._objects[name]
        joint = dst.joint(b.model.body_jntadr[body])
        joint.qpos[:], joint.qvel[:], joint.qfrc_applied[:] = q, v, effort
        dst.xfrc_applied[body] = force
    mj.mj_forward(b.model, dst)
    b._sync_pinions(dst)
    b.render_enabled = a.render_enabled
    b._encoders = deepcopy(a._encoders)
    b._trail, b._sample_time = deepcopy(a._trail), a._sample_time
    for key, meter in b._drive_meters.items():
        meter.restore(a._drive_meters[key])
    new.clock, new.status = old.clock, old.status
    new.command_timestamp, new._last_issue = old.command_timestamp, old._last_issue
    new.teach.last_record = old.teach.last_record


def _install(w, objects, states):
    # MainWindow._change 会主动保存。此处沿用验证、编译和窗口重绑，保留磁盘基线。
    project = Project(w.project.root, deepcopy(w.project.data))
    project.data["scene"] = deepcopy(objects)
    project.validate()
    session = Session(project)
    saved, selected = w._saved_project_data, w.selected
    try:
        _carry(w.session, session, states)
        w.placement.applying = True
        try:
            w._switch(project, session, keep_view=True, placement=True)
        finally:
            w.placement.applying = False
            w._saved_project_data = saved
    except BaseException:
        if w.session is not session:
            session.close()
        raise
    if selected and tuple(selected) in w.nodes:
        w.select_node(*selected)
    w.placement.sync()
    w.setWindowTitle(w.windowTitle() + "[*]")
    w.setWindowModified(project.data != saved)


def _can_undo(w):
    undo = getattr(w, "_block_sync_undo", None)
    return bool(undo and w.project is undo[0] and w.project.data["scene"] == undo[1])


def _undo_action(w):
    if not hasattr(w, "_block_sync_action"):
        menu = next(menu for menu in w.placement.undo.associatedObjects() if isinstance(menu, W.QMenu))
        w._block_sync_action = w._action(menu, "undo_block_sync", "撤销上次三色方块同步", lambda: undo_blocks(w))
        w._block_sync_action.setEnabled(False)
        def refresh():
            w._block_sync_action.setEnabled(_can_undo(w))
            w.setWindowModified(w.project.data != w._saved_project_data)
        menu.aboutToShow.connect(refresh)
        w.windowTitleChanged.connect(refresh)
        w.findChild(G.QAction, "action_save").triggered.connect(refresh)
    return w._block_sync_action


def apply_blocks(window, rows, *, presented_edge=None):
    """内置预览已经使用工程坐标。旧 v1 本机管道仍发送以 8、9 边为基准的坐标。"""
    _idle(window)
    edge = read_edge(window.project)
    if presented_edge is not None and presented_edge != edge:
        raise ValueError("底座方向已变化，请重新打开视觉清洗并核对桌码")
    data = window.project.data
    scene = data["scene"]
    name = data.get("name")
    legacy = (isinstance(name, str) and name in _LEGACY and data.get("physics_source") == _LEGACY[name]
              and not any(_TAG in obj for obj in scene))
    preserved = [obj for obj in scene if not _owned(obj, legacy)]
    names = {obj["name"] for obj in preserved}
    removed = {obj["name"] for obj in scene} - names
    model = window.session.engine.model
    used = names | ({model.geom(i).name for i in range(model.ngeom)} - removed)
    blocks = _blocks(rows, used, rotate=presented_edge is None and edge == OPPOSITE_EDGE)
    states = _block_states(window.session.engine)
    prior = {k: states.pop(k) for k in removed}
    action = _undo_action(window)
    updated = preserved + blocks
    _install(window, updated, states)
    window._block_sync_undo = (window.project, updated, deepcopy(scene), prior, {b["name"] for b in blocks})
    action.setEnabled(True)
    window.log(f"已同步 {len(blocks)} 块 · {edge_label(edge)}内角中点为世界原点 · 方块 50 mm，质量与摩擦为估计值。"
               "场景尚未写盘，可在「场景」菜单撤销本次同步。")
    return len(blocks)


def undo_blocks(window):
    """仅撤销最近一次同步，不能跨工程或覆盖后续场景编辑。"""
    _idle(window)
    if not _can_undo(window):
        raise RuntimeError("当前工程没有可撤销的方块同步")
    _, _, scene, prior, added = window._block_sync_undo
    states = _block_states(window.session.engine)
    for name in added:
        states.pop(name)
    _install(window, scene, {**states, **prior})
    window._block_sync_undo = None
    window._block_sync_action.setEnabled(False)
    window.log("已撤销上次三色方块同步，磁盘工程保持原样。")
