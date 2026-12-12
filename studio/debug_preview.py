"""Qt display of an already encoded debugger thumbnail."""
from math import isfinite

from PySide6 import QtCore as C, QtGui as G, QtWidgets as W

from .debug_frame import MAX_HEIGHT, MAX_WIDTH


class _Canvas(W.QLabel):
    def __init__(self, parent):
        super().__init__(parent)
        self.setAlignment(C.Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(W.QSizePolicy.Policy.Ignored, W.QSizePolicy.Policy.Expanding)
        self.setMinimumSize(60, 55)
        self.setStyleSheet('background:#20303b;color:#ced9dc;')
        self.original = None

    def update_image(self, image):
        self.original = G.QPixmap.fromImage(image) if image is not None else None
        if self.original is None:
            self.setText('当前断点没有可预览的图像')
        else:
            self._fit()

    def _fit(self):
        if self.original is not None:
            self.setPixmap(self.original.scaled(self.contentsRect().size(),
                           C.Qt.AspectRatioMode.KeepAspectRatio, C.Qt.TransformationMode.FastTransformation))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()


class DebugImageView(W.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)
        self.caption = W.QLabel()
        self.caption.setTextFormat(C.Qt.TextFormat.PlainText)
        self.caption.setWordWrap(True)
        self.canvas = _Canvas(self)
        layout.addWidget(self.caption)
        layout.addWidget(self.canvas, 1)
        self.set_preview(None)

    def set_preview(self, preview):
        self.caption.clear()
        self.canvas.update_image(None)
        if type(preview) is not dict:
            return
        width, height = preview.get('width'), preview.get('height')
        ow, oh = preview.get('original_width'), preview.get('original_height')
        if not all(type(n) is int and n > 0 for n in (width, height, ow, oh)):
            return
        if width > min(ow, MAX_WIDTH) or height > min(oh, MAX_HEIGHT):
            return
        kind, fmt = preview.get('kind'), preview.get('format')
        source, raw = preview.get('source'), preview.get('data')
        if type(source) is not str or type(raw) is not bytes:
            return
        if (kind, fmt) == ('bgr', 'RGB888'):
            image_format, stride, label = G.QImage.Format.Format_RGB888, width * 3, 'BGR 彩色'
        elif kind in ('gray','depth') and fmt == 'Grayscale8':
            image_format, stride = G.QImage.Format.Format_Grayscale8, width
            label = '单通道灰度' if kind == 'gray' else '米制深度'
        else:
            return
        if len(raw) != stride * height:
            return
        if kind == 'depth':
            interval = preview.get('range_m')
            if interval is None:
                label += ' · 无有效深度'
            elif (type(interval) is list and len(interval) == 2
                  and all(type(n) in (int,float) and isfinite(n) for n in interval)):
                label += f' · 采样 {interval[0]:.3g}–{interval[1]:.3g} m · 近亮远暗'
            else:
                return
        text = f'{source} · {label} · {ow}×{oh}'
        if (ow, oh) != (width, height):
            text += f' → {width}×{height}'
        self.caption.setText(text)
        image = G.QImage(raw, width, height, stride, image_format).copy()
        self.canvas.update_image(image)
