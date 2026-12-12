"""Check actual rendered chart pixels, not just the backing samples."""
import os
from pathlib import Path

import numpy as np
from PySide6 import QtGui as G


def configure_font(app):
    if app.platformName()=="offscreen":
        from studio.experiment_movie import _film_font
        font=app.font()
        font.setFamily(_film_font(app))
        symbols=Path(os.environ.get("WINDIR","C:/Windows"))/"Fonts"/"seguisym.ttf"
        if symbols.is_file() and not G.QFontMetrics(font).inFontUcs4(ord("↔")):
            index=G.QFontDatabase.addApplicationFont(str(symbols))
            if index>=0:
                font.setFamilies(font.families()+G.QFontDatabase.applicationFontFamilies(index))
        app.setFont(font)


def check_curves(plot, count):
    plot.grab()
    assert plot.background is not None
    image=plot.background.toImage().convertToFormat(G.QImage.Format.Format_RGBA8888)
    pixels=np.frombuffer(image.constBits(),np.uint8).reshape(-1,4)[:,:3]
    for color in plot.colors[:count]:
        expected=G.QColor(color).getRgb()[:3]
        assert np.count_nonzero(np.all(pixels==expected,axis=1))>=32, f"未绘制曲线 {color}"
