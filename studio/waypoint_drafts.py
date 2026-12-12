"""Local crash recovery for unfinished joint waypoint tables, including unfinished cells."""
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path

from PySide6 import QtCore as C, QtWidgets as W

from .editor_drafts import DraftStore
from .motion_timing import validate_limits
from .project import atomic_write
from .waypoints import MAX_POINTS, finite


SCHEMA = "armstudio.waypoint-draft/v1"
MAX_BYTES = 8*1024*1024


def signature(model):
    return sha256(json.dumps(model,ensure_ascii=True,sort_keys=True,allow_nan=False,
                             separators=(",",":")).encode()).hexdigest()


class WaypointStore(DraftStore):
    def read(self,file):
        if file.parent!=self.bucket or file.suffix!=".json" or file.is_symlink():
            raise ValueError("草稿位置无效")
        with file.open("rb") as stream:
            raw=stream.read(MAX_BYTES+1)
        if len(raw)>MAX_BYTES:
            raise ValueError("草稿超过 8 MiB")
        try:
            d=json.loads(raw)
        except RecursionError as exc:
            raise ValueError("草稿嵌套过深") from exc
        if not isinstance(d,dict) or d.get("schema")!=SCHEMA or not isinstance(d.get("time"),str):
            raise ValueError("无法识别路点草稿")
        name=d.get("path")
        if name is not None and (not isinstance(name,str) or Path(name).name!=name
                or not name.endswith(".waypoints.json") or ":" in name):
            raise ValueError("草稿原文件名无效")
        return d

    def put(self,data):
        raw=json.dumps(data,ensure_ascii=False,separators=(",",":"),allow_nan=False).encode("utf8")
        if len(raw)>MAX_BYTES:
            raise ValueError("草稿超过 8 MiB，请直接另存为路点文件")
        self.bucket.mkdir(parents=True,exist_ok=True)
        if not self.lock:
            self.lock=self.claim(self.path)
            if not self.lock:
                raise OSError("草稿正在使用")
        atomic_write(self.path,raw)


class WaypointDrafts:
    def __init__(self,owner):
        self.owner=owner
        self.store=WaypointStore(owner.project.root,owner.host.recent.profile/"waypoint-drafts")
        self.timer=C.QTimer(owner,interval=320,singleShot=True)
        self.timer.timeout.connect(self.flush)

    def clear(self):
        self.timer.stop()
        try:
            self.store.clear()
        except OSError as exc:
            self.owner.host.statusBar().showMessage("未能清理本机路点草稿 · "+str(exc),8000)

    def flush(self):
        self.timer.stop()
        o=self.owner
        if not o.dirty:
            self.clear()
            return True
        try:
            cells=[]
            for i in range(o.table.rowCount()):
                row=[]
                for j in range(o.table.columnCount()):
                    item=o.table.item(i,j)
                    label,value=item.data(C.Qt.UserRole)
                    row.append([item.text(),label,value])
                cells.append(row)
            self.store.put(dict(schema=SCHEMA,time=datetime.now().astimezone().isoformat(timespec="seconds"),
                                path=o.path.name if o.path else None,digest=o.digest,model=signature(o.model),
                                names=o.names,rows=cells,limits=o.limits,origin=o.origin,start=o.start_pose,
                                spacing=o.spacing.value(),selected=o.table.currentRow()))
            return True
        except (OSError,TypeError,ValueError) as exc:
            o.status.setText("路点在窗口中保留，本机恢复副本写入失败 · "+str(exc))
            o.host.statusBar().showMessage(o.status.text(),8000)
            return False

    def refresh(self):
        rows=self.store.available()
        self.owner.recover_btn.setVisible(bool(rows))
        self.owner.recover_btn.setText(f"恢复草稿 ({len(rows)})…")
        return rows

    def choose(self):
        if self.owner.run:
            return
        rows=self.refresh()
        if not rows:
            return
        choices=[f"{i}　{time}　{name or '未命名路点'}" for i,(_,time,name) in enumerate(rows,1)]
        name,ok=W.QInputDialog.getItem(self.owner,"恢复本机草稿","选择退出前的路点表",choices,0,False)
        if ok and name in choices:
            self.restore(rows[choices.index(name)][0])
        self.refresh()

    def restore(self,file):
        o=self.owner
        if o.run or o.session is not o.host.session:
            o.status.setText("请先结束轨迹或重新打开当前模型的路点表")
            return False
        if file.parent!=self.store.bucket or file==self.store.path:
            return False
        guard=self.store.claim(file)
        if not guard:
            o.status.setText("另一个窗口正在使用这份草稿")
            return False
        try:
            d=self.store.read(file)
            if d["model"]!=signature(o.model) or d["names"]!=o.names:
                raise ValueError("模型、底座或驱动参数已变化。切回原配置后可恢复，草稿已保留。")
            rows=d["rows"]
            if (not isinstance(rows,list) or len(rows)>MAX_POINTS or
                any(not isinstance(r,list) or len(r)!=len(o.names)+1 or
                    any(not isinstance(c,list) or len(c)!=3 or
                        not isinstance(c[0],str) or not isinstance(c[1],str) or not finite(c[2])
                        for c in r) for r in rows)):
                raise ValueError("路点草稿表格无效")
            start,step,selected=d["start"],d["spacing"],d["selected"]
            if (not isinstance(start,dict) or set(start)!=set(o.names) or not all(map(finite,start.values()))
                or not finite(step) or not .001<=step<=86400 or type(selected) is not int
                or not isinstance(d["origin"],str) or len(d["origin"])>1024):
                raise ValueError("路点草稿的起点、间隔或来源无效")
            validate_limits(d["limits"],o.model["drives"])
            path=o.location(o.project.root/"motions"/d["path"]) if d["path"] else None
            same=bool(path and path.is_file() and path.stat().st_size<=MAX_BYTES and
                      sha256(path.read_bytes()).hexdigest()==d.get("digest"))
            if not o.may_leave():
                return False
            o.path,o.digest=(path,d["digest"]) if same else (None,None)
            o.origin,o.limits,o.start_pose=d["origin"],d["limits"],start
            o.spacing.setValue(step)
            o.loading=True
            try:
                o.table.setRowCount(0)
                o.table.setRowCount(len(rows))
                for i,r in enumerate(rows):
                    for j,(text,label,value) in enumerate(r):
                        item=W.QTableWidgetItem(text)
                        item.setData(C.Qt.UserRole,(label,value))
                        o.table.setItem(i,j,item)
            finally:
                o.loading=False
            if rows:
                o.table.selectRow(max(0,min(selected,len(rows)-1)))
            o.edited()
            if not self.flush():
                return False
            file.unlink()
            detail="。原文件已变化或移除，请另存为新文件" if path and not same else ""
            invalid=("。请先修正表格输入" if rows and not o.plot.curve else "")
            o.status.setText(f"已恢复 {len(rows)} 个路点，尚未写入工程"+detail+invalid)
            return True
        except (OSError,KeyError,ValueError,TypeError,RecursionError) as exc:
            o.status.setText("恢复未完成 · "+str(exc))
            return False
        finally:
            guard.unlock()
