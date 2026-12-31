"""Draw the Mac installer window's background: packaging/dmg/background.png and background@2x.png.

A pale steel plate with a fine grid and corner marks, like a laser bed, and the laser's
dashed path from the app to Applications. It is light on purpose: Finder draws the icon
names in dark text.

    python tools/make_dmg_background.py

The positions match packaging/dmg/settings.py (a 640 x 400 window, 128 px icons).
"""

import os
import sys

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication, QImage, QPainter, QPainterPath, QPen
from PySide6.QtSvg import QSvgRenderer

ROOT = os.path.join(os.path.dirname(__file__), os.pardir)
OUT = os.path.join(ROOT, "packaging", "dmg")
MARK = os.path.join(ROOT, "src", "xeroform", "gui", "assets", "xeroform-mark.svg")

W, H = 640, 400
APP, APPS = (160, 190), (480, 190)  # icon centres, as in settings.py
INK, MUTED, LASER = QColor("#2a2833"), QColor("#7a7786"), QColor("#f28a5c")


def draw(scale: int) -> QImage:
    img = QImage(W * scale, H * scale, QImage.Format_ARGB32)
    img.fill(QColor("#eeedf2"))
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(scale, scale)

    # the bed: a 10 px grid, every fifth line stronger
    for i, step in enumerate(range(0, max(W, H) + 1, 10)):
        p.setPen(QPen(QColor(0, 0, 0, 18 if i % 5 else 30), 0.6))
        if step <= W:
            p.drawLine(QPointF(step, 0), QPointF(step, H))
        if step <= H:
            p.drawLine(QPointF(0, step), QPointF(W, step))

    # registration marks in the corners
    p.setPen(QPen(MUTED, 1.0))
    for x, y in ((24, 24), (W - 24, 24), (24, H - 24), (W - 24, H - 24)):
        p.drawLine(QPointF(x - 7, y), QPointF(x + 7, y))
        p.drawLine(QPointF(x, y - 7), QPointF(x, y + 7))
        p.drawEllipse(QPointF(x, y), 3.5, 3.5)

    # name, top left
    svg = open(MARK, encoding="utf-8").read().replace('fill="#fff"', f'fill="{INK.name()}"')
    QSvgRenderer(svg.encode()).render(p, QRectF(44, 34, 52 * 0.42, 74 * 0.42))
    title = QFont("Inter", 15)
    title.setWeight(QFont.DemiBold)
    p.setFont(title)
    p.setPen(INK)
    p.drawText(QPointF(72, 55), "Tenth Slicer")
    after = 72 + p.fontMetrics().horizontalAdvance("Tenth Slicer") + 10
    small = QFont("Inter", 10)
    p.setFont(small)
    p.setPen(MUTED)
    p.drawText(QPointF(after, 55), "SLS slicer for the Tenth printer")

    # the laser's path: a dashed arc from the app to Applications, with the spot at its end
    path = QPainterPath(QPointF(APP[0] + 78, APP[1]))
    path.cubicTo(QPointF(285, APP[1] - 46), QPointF(355, APP[1] - 46), QPointF(APPS[0] - 82, APPS[1]))
    pen = QPen(LASER, 2.2, Qt.CustomDashLine, Qt.RoundCap)
    pen.setDashPattern([3, 3])
    p.setPen(pen)
    p.drawPath(path)
    tip = QPointF(APPS[0] - 82, APPS[1])
    p.setPen(Qt.NoPen)
    p.setBrush(LASER)
    arrow = QPainterPath(tip + QPointF(4, 2))
    arrow.lineTo(tip + QPointF(-9, -6))
    arrow.lineTo(tip + QPointF(-4, 6))
    arrow.closeSubpath()
    p.drawPath(arrow)
    glow = QColor(LASER)
    glow.setAlpha(60)
    p.setBrush(glow)
    p.drawEllipse(QPointF(APP[0] + 78, APP[1]), 6, 6)
    p.setBrush(LASER)
    p.drawEllipse(QPointF(APP[0] + 78, APP[1]), 3, 3)

    # what to do, under the arrow
    hint = QFont("Inter", 12)
    hint.setWeight(QFont.Medium)
    p.setFont(hint)
    p.setPen(INK)
    p.drawText(QRectF(0, 300, W, 20), Qt.AlignHCenter, "Drag Tenth Slicer onto Applications")
    p.setFont(small)
    p.setPen(MUTED)
    p.drawText(
        QRectF(0, 322, W, 18), Qt.AlignHCenter, "Not signed yet: the first time, open it from Privacy & Security"
    )
    p.end()
    return img


if __name__ == "__main__":
    QGuiApplication(sys.argv[:1])
    os.makedirs(OUT, exist_ok=True)
    draw(1).save(os.path.join(OUT, "background.png"))
    draw(2).save(os.path.join(OUT, "background@2x.png"))
    print("wrote packaging/dmg/background.png and background@2x.png")
