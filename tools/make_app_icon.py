"""用相同的关节、连杆和夹指轮廓生成 Windows 多尺寸图标。"""
from pathlib import Path
import struct

from PySide6 import QtCore as C, QtGui as G

SIZES = (16,24,32,48,64,128,256)


def tile(size):
    image=G.QImage(size,size,G.QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(C.Qt.transparent)
    p=G.QPainter(image)
    p.setRenderHint(G.QPainter.RenderHint.Antialiasing)
    p.scale(size/64,size/64)
    bg=G.QLinearGradient(0,0,64,64)
    bg.setColorAt(0,G.QColor("#17454c"))
    bg.setColorAt(1,G.QColor("#102c37"))
    p.setPen(C.Qt.NoPen)
    p.setBrush(bg)
    p.drawRoundedRect(C.QRectF(1,1,62,62),12,12)
    def line(a,b,width,color):
        p.setPen(G.QPen(G.QColor(color),width,C.Qt.SolidLine,C.Qt.RoundCap))
        p.drawLine(C.QPointF(*a),C.QPointF(*b))
    def circle(x,y,r,color):
        p.setPen(C.Qt.NoPen)
        p.setBrush(G.QColor(color))
        p.drawEllipse(C.QPointF(x,y),r,r)
    base,elbow,wrist=(17,43),(29,17),(45,25)
    line(base,elbow,8,"#75dec7")
    line(elbow,wrist,7,"#dcfff0")
    line(base,(17,49),8,"#dcfff0")
    line((9,51),(28,51),5,"#dcfff0")
    for x,y in (base,elbow):
        circle(x,y,5.8,"#dbfff0")
        circle(x,y,2.3,"#184a50")
    line(wrist,(48,30),5,"#ffc17b")
    line((44,32),(52,27),3.7,"#ffc17b")
    line((44,32),(47,38),3.7,"#ffc17b")
    line((52,27),(56,33),3.7,"#ffc17b")
    p.end()
    buf=C.QBuffer()
    buf.open(C.QIODevice.WriteOnly)
    if not image.save(buf,"PNG"):
        raise RuntimeError("Qt 无法编码 PNG 图标")
    return bytes(buf.data())


def write(path):
    images=[tile(size) for size in SIZES]
    offset=6+16*len(images)
    with path.open("wb") as out:
        out.write(struct.pack("<HHH",0,1,len(images)))
        for size,data in zip(SIZES,images):
            out.write(struct.pack("<BBBBHHII",size%256,size%256,0,0,1,32,len(data),offset))
            offset+=len(data)
        for data in images:
            out.write(data)


if __name__=="__main__":
    write(Path(__file__).resolve().parents[1]/"assets/armstudio.ico")
