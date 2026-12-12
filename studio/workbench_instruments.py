"""Live camera and joint instrumentation for the current desktop session."""
from collections import deque
import csv
from datetime import datetime
import json
from pathlib import Path

import numpy as np
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .ui_widgets import FormDialog


def qimage(bgr):
    array = np.ascontiguousarray(bgr, dtype=np.uint8)
    h, w, _ = array.shape
    return G.QImage(array.data, w, h, array.strides[0], G.QImage.Format.Format_BGR888).copy()


class Plot(W.QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumSize(330, 200)
        self.series = []
        self.unit = ""

    def show_samples(self, series, unit):
        self.series, self.unit = series, unit
        self.update()

    def paintEvent(self, event):
        p = G.QPainter(self)
        p.fillRect(self.rect(), G.QColor("#172a32"))
        p.setRenderHint(G.QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        left, top, bottom = 68, 25, h-35
        p.setPen(G.QColor("#a9bfc5"))
        if not self.series:
            p.drawText(self.rect(), C.Qt.AlignmentFlag.AlignCenter, "等待关节传感器采样")
            return
        t1 = self.series[-1][0]
        t0 = max(0., t1-10.)
        span = max(min(t1,10.), 1.)
        points = [(t,v) for t,v in self.series if t>=t0]
        low, high = min(v for t,v in points), max(v for t,v in points)
        pad = max(.001, (high-low)*.1)
        low, high = low-pad, high+pad
        for i in range(5):
            y = top+(bottom-top)*i/4
            p.setPen(G.QColor("#34505b"))
            p.drawLine(C.QPointF(left,y), C.QPointF(w-18,y))
            p.setPen(G.QColor("#b9cdd2"))
            p.drawText(C.QRectF(0,y-10,left-7,20), C.Qt.AlignmentFlag.AlignRight |
                       C.Qt.AlignmentFlag.AlignVCenter, f"{high-(high-low)*i/4:.3g}")
        path = G.QPainterPath()
        for index,(t,v) in enumerate(points):
            xy = C.QPointF(left+(w-left-18)*(t-t0)/span, bottom-(bottom-top)*(v-low)/(high-low))
            if index:
                path.lineTo(xy)
            else:
                path.moveTo(xy)
        p.setPen(G.QPen(G.QColor("#73e0cb"), 2.5))
        p.drawPath(path)
        p.drawEllipse(xy, 2.5, 2.5)
        p.setPen(G.QColor("#c9d9de"))
        p.drawText(left, top-6, self.unit)
        p.drawText(left,bottom+23,f"{t0:.2f} s")
        p.drawText(w-75,bottom+23,f"{t0+span:.2f} s")


class Instruments(W.QMainWindow):
    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.setWindowTitle("虚拟仪器 · ArmStudio")
        self.resize(900, 600)
        self.frame = self.recording = None
        self.next_frame_time = 0.
        self.rows = deque(maxlen=24000)
        self.last_sensor_t = {}
        self.last_clock = None
        self.segment = 0
        self.tabs = W.QTabWidget()
        self.tabs.setObjectName("instrumentTabs")
        self.setCentralWidget(self.tabs)
        self.camera = W.QComboBox()
        self.camera.setObjectName("cameraSelect")
        self.sensor = W.QComboBox()
        self.sensor.setObjectName("sensorSelect")
        cam_panel, cam = self._page("相机")
        self._device_bar(cam, self.camera, "cameras")
        self.preview = W.QLabel("请选择相机")
        self.preview.setObjectName("cameraPreview")
        self.preview.setAlignment(C.Qt.AlignmentFlag.AlignCenter)
        self.preview.setMinimumSize(260, 170)
        self.preview.setSizePolicy(W.QSizePolicy.Policy.Ignored, W.QSizePolicy.Policy.Expanding)
        self.preview.setStyleSheet("background:#18282f;color:#bfced4;")
        cam.addWidget(self.preview, 1)
        self.camera_info = W.QLabel()
        self.camera_info.setObjectName("cameraReadout")
        self.camera_info.setWordWrap(True)
        cam.addWidget(self.camera_info)
        actions = W.QHBoxLayout()
        self.depth = W.QCheckBox("深度（m）")
        self.depth.setObjectName("depthPreview")
        self.depth.toggled.connect(self._camera_changed)
        actions.addWidget(self.depth)
        actions.addStretch()
        self.cloud_button = host._button("点云（需深度）","instrumentPointCloud",self.show_cloud)
        self.cloud_button.setEnabled(False)
        self.cloud_button.setToolTip("勾选深度后可在三维中查看当前采帧。")
        actions.addWidget(self.cloud_button)
        actions.addWidget(host._button("保存当前帧","captureFrame",self.save_frame))
        self.record_btn = host._button("开始录像","recordCamera",self.toggle_record)
        actions.addWidget(self.record_btn)
        cam.addLayout(actions)
        sen_panel, sen = self._page("关节传感器")
        self._device_bar(sen, self.sensor, "sensors")
        self.plot = Plot()
        self.plot.setObjectName("sensorPlot")
        sen.addWidget(self.plot,1)
        self.sensor_info = W.QLabel()
        self.sensor_info.setObjectName("sensorReadout")
        self.sensor_info.setWordWrap(True)
        sen.addWidget(self.sensor_info)
        row = W.QHBoxLayout()
        row.addWidget(W.QLabel("界面采样最高 20 Hz · 缓存最近 24,000 条读数"))
        row.addStretch()
        row.addWidget(host._button("导出 CSV…","exportSensors",self.choose_csv))
        sen.addLayout(row)
        from .workbench_multiview import CameraPairPage
        self.pair = CameraPairPage(host)
        self.tabs.addTab(self.pair,"双相机")
        self.camera.currentIndexChanged.connect(self._camera_changed)
        self.sensor.currentIndexChanged.connect(self._draw_plot)
        self.timer = C.QTimer(self,interval=50)
        self.timer.timeout.connect(self._tick)
        self.refresh_devices()

    def _page(self, label):
        page = W.QWidget()
        self.tabs.addTab(page,label)
        return page, W.QVBoxLayout(page)

    def _device_bar(self, layout, combo, field):
        line = W.QHBoxLayout()
        line.addWidget(combo,1)
        for suffix, label, fn in [
            ("New","添加…",lambda:self.edit_device(field,True)),
            ("Edit","配置…",lambda:self.edit_device(field,False)),
            ("Delete","移除",lambda:self.remove_device(field)),
        ]:
            line.addWidget(self.host._button(label,field+suffix,fn))
        layout.addLayout(line)

    def _configs(self, field):
        if field=="cameras":
            return self.host.session.cameras()
        return {key:{k:v for k,v in s.items() if k not in ("time","value","unit","raw_count")}
                for key,s in self.host.session.sensors().items()}

    def refresh_devices(self):
        self.stop_record()
        self.pair.refresh()
        self.frame = None
        if self.rows:
            self.segment += 1
        self.last_sensor_t.clear()
        self.last_clock = None
        for field,combo in [("cameras",self.camera),("sensors",self.sensor)]:
            old = combo.currentText()
            combo.blockSignals(True)
            combo.clear()
            combo.addItems(self._configs(field))
            if combo.findText(old)>=0:
                combo.setCurrentText(old)
            combo.blockSignals(False)
        self.preview.setText("等待相机画面" if self.camera.count() else "当前项目未配置相机")
        self.camera_info.clear()
        self._draw_plot()
        if self.isVisible():
            self.timer.start()

    def edit_device(self, field, create):
        configs = self._configs(field)
        combo = self.camera if field=="cameras" else self.sensor
        if not create and not combo.currentText():
            raise ValueError("请先选择设备")
        if field == "cameras":
            seed = next(iter(configs.values()), dict(mount="world",pos=[0.,0.,.5],quat=[1.,0.,0.,0.],
                                                     width=640,height=480,fovy_deg=48.))
            current = dict(seed, name="camera") if create else configs[combo.currentText()]
            dialog = FormDialog("虚拟相机", self)
            f = dialog.fields
            f.add("name","名称",current["name"])
            f.add("mount","挂载连杆",current["mount"],["world",*self.host.description["links"]])
            f.add("pos","局部位置 XYZ / m",current["pos"])
            f.add("quat","局部四元数 w x y z",current["quat"])
            f.add("fovy_deg","垂直视场角 / °",current["fovy_deg"])
            f.add("size","宽 高 / px",[current["width"],current["height"]])
            if not dialog.exec():
                return
            size = f.numbers("size",2)
            if not all(v.is_integer() for v in size):
                raise ValueError("分辨率须为整数像素")
            config = dict(name=f.value("name"),mount=f.value("mount"),pos=f.numbers("pos",3),
                          quat=f.numbers("quat",4),fovy_deg=f.numbers("fovy_deg",1)[0],
                          width=int(size[0]),height=int(size[1]))
        else:
            joints = list(self.host.session.joints())
            if not joints:
                raise ValueError("请先添加机器人关节")
            current = (dict(name="joint_sensor",joint=joints[0],kind="position",rate_hz=20.,bias=0.,resolution=0.)
                       if create else configs[combo.currentText()])
            dialog = FormDialog("关节传感器", self)
            f = dialog.fields
            f.add("name","名称",current["name"])
            f.add("joint","关节",current["joint"],joints)
            f.add("kind","测量量",current["kind"],["position","velocity"])
            f.add("rate_hz","采样频率 / Hz",current["rate_hz"])
            f.add("bias","偏置 / SI",current["bias"])
            f.add("resolution","分辨率 / SI",current["resolution"])
            f.add("bits","单圈位数（0 表示普通）",current.get("bits",0))
            f.add("direction","单圈计数方向",str(current.get("direction",1)),["1","-1"])
            if not dialog.exec():
                return
            config = {k:f.value(k) for k in ("name","joint","kind")}
            config.update({k:f.numbers(k,1)[0] for k in ("rate_hz","bias","resolution")})
            bits=f.numbers("bits",1)[0]
            if bits:
                if not bits.is_integer():
                    raise ValueError("单圈位数须为整数")
                config.update(bits=int(bits),direction=int(f.value("direction")))
        key = config["name"]
        if not key or (key in configs and (create or key!=combo.currentText())):
            raise ValueError("设备名须非空且唯一")
        if not create:
            configs.pop(combo.currentText())
        configs[key] = config
        self.host._change(lambda p:p.data.update({field:list(configs.values())}))
        combo.setCurrentText(key)

    def remove_device(self, field):
        combo = self.camera if field=="cameras" else self.sensor
        name = combo.currentText()
        if not name:
            return
        if W.QMessageBox.question(self,"移除设备",f"移除 {name} 并重置仿真？") != W.QMessageBox.StandardButton.Yes:
            return
        configs = self._configs(field)
        configs.pop(name)
        self.host._change(lambda p:p.data.update({field:list(configs.values())}))

    def _camera_changed(self, *_):
        self.stop_record()
        self.frame = None
        self.cloud_button.setEnabled(False)
        self.cloud_button.setText("点云（需深度）")
        if self.isVisible():
            self.timer.start()

    def _sample_sensors(self, sensors):
        for name,sensor in sensors.items():
            stamp = sensor["time"]
            if self.last_sensor_t.get(name) != stamp:
                self.rows.append((self.segment,stamp,name,sensor["joint"],sensor["kind"],sensor["value"],
                                  sensor["unit"],sensor.get("raw_count")))
                self.last_sensor_t[name] = stamp

    def _draw_plot(self, *_):
        name = self.sensor.currentText()
        samples = [(row[1],row[5]) for row in self.rows if row[0]==self.segment and row[2]==name
                   and self.last_clock is not None and row[1]>=self.last_clock-10]
        sensor = self.host.session.sensors().get(name)
        if sensor:
            self.plot.show_samples(samples,sensor["unit"])
            raw=(f"   ·   单圈码 {sensor['raw_count']} / {2**sensor['bits']-1}"
                 if sensor.get("bits") and sensor.get("raw_count") is not None else "")
            self.sensor_info.setText(f"{sensor['joint']}    {sensor['value']:.6g} {sensor['unit']}   ·   "
                                     f"仿真 {sensor['time']:.3f} s   ·   设备采样率 {sensor['rate_hz']:g} Hz{raw}")
        else:
            self.plot.show_samples([],"")
            self.sensor_info.setText("当前项目未配置关节传感器")

    def _tick(self):
        try:
            clock = self.host.session.clock
            if self.last_clock is not None and clock < self.last_clock:
                self.stop_record()
                self.last_sensor_t.clear()
                self.segment += 1
                self.frame = None
            self.last_clock = clock
            sensors = self.host.session.sensors()
            self._sample_sensors(sensors)
            if self.tabs.currentIndex()==1:
                self._draw_plot()
            name = self.camera.currentText()
            if not name or (self.tabs.currentIndex()!=0 and self.recording is None):
                return
            if self.frame is None or clock+1e-8 >= self.next_frame_time:
                if self.frame is None:
                    self.next_frame_time = clock
                self.frame = self.host.session.capture(name,depth=self.depth.isChecked())
                # Schedule against simulation time to avoid drifting to 10 fps on a 20 Hz display timer.
                self.next_frame_time += (max(0,int((clock-self.next_frame_time)*15))+1)/15
                self._draw_frame()
                if self.recording is not None:
                    self.recording.append(self.frame,sensors)
        except Exception as exc:
            self.stop_record()
            self.timer.stop()
            self.statusBar().showMessage(f"采集停止 · {exc}")
            self.host.log(f"虚拟仪器 · {exc}")

    def _draw_frame(self):
        frame = self.frame
        name = frame["name"]
        bgr = frame["bgr"]
        image = qimage(bgr)
        h,w = bgr.shape[:2]
        details = f"{name}   ·   {w} × {h}   ·   仿真 {frame['time']:.3f} s"
        depth = frame["depth"]
        self.cloud_button.setEnabled(depth is not None)
        self.cloud_button.setText("点云…" if depth is not None else "点云（需深度）")
        if depth is not None:
            finite = np.isfinite(depth)
            gray = np.zeros(depth.shape,np.uint8)
            if finite.any():
                low, high = np.percentile(depth[finite],[2,98])
                gray[finite] = np.clip(245-215*(depth[finite]-low)/max(float(high-low),1e-6),20,245)
                details += f"   ·   近亮远暗 {low:.3f}–{high:.3f} m（2–98%）"
            else:
                details += "   ·   视野内无有效深度"
            image = G.QImage(gray.data,w,h,gray.strides[0],G.QImage.Format.Format_Grayscale8).copy()
        self.preview.setPixmap(G.QPixmap.fromImage(image).scaled(self.preview.size(),C.Qt.AspectRatioMode.KeepAspectRatio,
                                                                 C.Qt.TransformationMode.SmoothTransformation))
        self.camera_info.setText(details)

    def show_cloud(self):
        from .workbench_point_cloud import open_cloud
        if self.frame is not None:
            return open_cloud(self, self.frame, "虚拟仪器")

    def save_frame(self):
        if self.frame is None:
            raise ValueError("等待有效画面后再保存")
        dest = self.host.project.root / "runs" / "captures" / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        dest.mkdir(parents=True)
        frame = self.frame
        if not qimage(frame["bgr"]).save(str(dest/"color.png")):
            raise OSError("无法保存 RGB 图像")
        if frame["depth"] is not None:
            np.save(dest/"depth_m.npy",frame["depth"],allow_pickle=False)
        metadata = {k:v for k,v in frame.items() if k not in ("depth","bgr")}
        h,w = frame["bgr"].shape[:2]
        metadata.update(width=w,height=h,camera_axes="OpenCV: +X right, +Y down, +Z forward",
                        depth_unit="m" if frame["depth"] is not None else None)
        (dest/"camera.json").write_text(json.dumps(metadata,indent=2,ensure_ascii=False),encoding="utf8")
        self.statusBar().showMessage(f"已保存 {dest}")
        self.host.log(f"相机帧 {dest}")
        return dest

    def toggle_record(self):
        if self.recording:
            self.stop_record()
            return
        if not self.camera.currentText():
            raise ValueError("请先选择相机")
        from .vision import Recording
        self.recording = Recording.create(self.host.project.root/"runs"/"video", fps=15)
        self.frame = None
        self.record_btn.setText("结束录像")
        self.statusBar().showMessage("正在录制 · 运行仿真以采集后续帧")
        self._tick()

    def stop_record(self):
        if self.recording is not None:
            record, self.recording = self.recording, None
            self.record_btn.setText("开始录像")
            record.close()
            self.statusBar().showMessage(f"录像已保存 {record.path}")
            self.host.log(f"相机录像 {record.path}")

    def choose_csv(self):
        if not self.rows:
            raise ValueError("尚无采样")
        path, _ = W.QFileDialog.getSaveFileName(self,"导出界面采样",
                 str(self.host.project.root/"sensors.csv"),"CSV (*.csv)")
        if path:
            self.export_csv(path)

    def export_csv(self,path):
        with Path(path).open("w",encoding="utf-8-sig",newline="") as out:
            writer = csv.writer(out)
            writer.writerow(("segment","sim_time_s","sensor","joint","kind","value","unit","raw_count"))
            writer.writerows(self.rows)
        self.statusBar().showMessage(f"已导出 {len(self.rows)} 条界面读数")

    def showEvent(self,event):
        self.timer.start()
        super().showEvent(event)

    def hideEvent(self,event):
        if getattr(self,"point_cloud",None) is not None:
            self.point_cloud.close()
        self.timer.stop()
        self.stop_record()
        super().hideEvent(event)
