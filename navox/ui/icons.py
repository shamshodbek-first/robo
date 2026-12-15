"""Refined Apple SF-Symbols inspired high-DPI vector icons painted with QPainter."""

from __future__ import annotations

import math
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap


def _make_canvas(size: int = 20) -> tuple[QPixmap, QPainter]:
    scale = 2
    pix = QPixmap(size * scale, size * scale)
    pix.setDevicePixelRatio(scale)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    return pix, p


def make_icon(name: str, color: str = "#e2e8f0", size: int = 18) -> QIcon:
    """Create a crisp balanced retina vector QIcon by name."""
    pix, p = _make_canvas(size)
    c = QColor(color)
    pen = QPen(c, 1.75, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)

    s = float(size)
    cx, cy = s / 2.0, s / 2.0

    if name in {"mic", "mic_off"}:
        cap_w, cap_h = s * 0.25, s * 0.39
        fill = QColor(c)
        fill.setAlpha(48)
        p.setBrush(fill)
        p.drawRoundedRect(QRectF(cx - cap_w / 2, s * 0.14, cap_w, cap_h), cap_w / 2, cap_w / 2)
        p.setBrush(Qt.BrushStyle.NoBrush)
        arc_r = s * 0.255
        p.drawArc(QRectF(cx - arc_r, s * 0.25, arc_r * 2, arc_r * 1.6), 180 * 16, 180 * 16)
        p.drawLine(QPointF(cx, s * 0.68), QPointF(cx, s * 0.86))
        p.drawLine(QPointF(cx - s * 0.14, s * 0.86), QPointF(cx + s * 0.14, s * 0.86))
        if name == "mic_off":
            p.setPen(QPen(QColor("#fb7185"), 1.9, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(s * 0.19, s * 0.19), QPointF(s * 0.81, s * 0.81))

    elif name == "eye":
        path = QPainterPath()
        path.moveTo(s * 0.11, cy)
        path.quadTo(cx, s * 0.18, s * 0.89, cy)
        path.quadTo(cx, s * 0.82, s * 0.11, cy)
        fill = QColor(c)
        fill.setAlpha(32)
        p.setBrush(fill)
        p.drawPath(path)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(cx, cy), s * 0.14, s * 0.14)
        p.setBrush(c)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QPointF(cx, cy), s * 0.055, s * 0.055)

    elif name == "camera":
        fill = QColor(c)
        fill.setAlpha(28)
        p.setBrush(fill)
        p.drawRoundedRect(QRectF(s * 0.14, s * 0.28, s * 0.72, s * 0.52), 3.4, 3.4)
        p.setBrush(Qt.BrushStyle.NoBrush)
        bump = QPainterPath()
        bump.moveTo(s * 0.34, s * 0.28)
        bump.lineTo(s * 0.40, s * 0.18)
        bump.lineTo(s * 0.60, s * 0.18)
        bump.lineTo(s * 0.66, s * 0.28)
        p.drawPath(bump)
        p.drawEllipse(QPointF(cx, s * 0.54), s * 0.135, s * 0.135)

    elif name == "chat":
        bubble = QPainterPath()
        bubble.addRoundedRect(QRectF(s * 0.14, s * 0.18, s * 0.72, s * 0.52), 4.6, 4.6)
        fill = QColor(c)
        fill.setAlpha(28)
        p.setBrush(fill)
        p.drawPath(bubble)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawLine(QPointF(s * 0.30, s * 0.70), QPointF(s * 0.24, s * 0.85))
        p.drawLine(QPointF(s * 0.24, s * 0.85), QPointF(s * 0.44, s * 0.70))
        p.drawLine(QPointF(s * 0.30, s * 0.39), QPointF(s * 0.70, s * 0.39))
        p.drawLine(QPointF(s * 0.30, s * 0.52), QPointF(s * 0.56, s * 0.52))

    elif name == "moon":
        moon = QPainterPath()
        moon.addEllipse(QPointF(cx, cy), s * 0.30, s * 0.30)
        cut = QPainterPath()
        cut.addEllipse(QPointF(cx + s * 0.14, cy - s * 0.12), s * 0.25, s * 0.25)
        crescent = moon.subtracted(cut)
        p.setBrush(c)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawPath(crescent)

    elif name == "power":
        arc_r = s * 0.30
        p.drawArc(QRectF(cx - arc_r, cy - arc_r + 1.0, arc_r * 2, arc_r * 2), 130 * 16, 280 * 16)
        p.drawLine(QPointF(cx, s * 0.16), QPointF(cx, cy + 0.5))

    elif name == "timer":
        p.drawEllipse(QPointF(cx, cy + s * 0.04), s * 0.31, s * 0.31)
        p.drawLine(QPointF(cx - s * 0.10, s * 0.14), QPointF(cx + s * 0.10, s * 0.14))
        p.drawLine(QPointF(cx, cy + s * 0.04), QPointF(cx, cy - s * 0.14))
        p.drawLine(QPointF(cx, cy + s * 0.04), QPointF(cx + s * 0.13, cy + s * 0.12))

    elif name == "pause":
        p.setBrush(c)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(s * 0.26, s * 0.22, s * 0.17, s * 0.56), 1.5, 1.5)
        p.drawRoundedRect(QRectF(s * 0.57, s * 0.22, s * 0.17, s * 0.56), 1.5, 1.5)

    elif name == "play":
        tri = QPainterPath()
        tri.moveTo(s * 0.30, s * 0.20)
        tri.lineTo(s * 0.78, cy)
        tri.lineTo(s * 0.30, s * 0.80)
        tri.closeSubpath()
        p.setBrush(c)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawPath(tri)

    elif name == "bolt":
        bolt = QPainterPath()
        bolt.moveTo(s * 0.56, s * 0.12)
        bolt.lineTo(s * 0.24, s * 0.54)
        bolt.lineTo(s * 0.48, s * 0.54)
        bolt.lineTo(s * 0.42, s * 0.88)
        bolt.lineTo(s * 0.76, s * 0.44)
        bolt.lineTo(s * 0.52, s * 0.44)
        bolt.closeSubpath()
        p.setBrush(c)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawPath(bolt)

    elif name in {"settings", "sliders"}:
        p.drawEllipse(QPointF(cx, cy), s * 0.12, s * 0.12)
        p.drawEllipse(QPointF(cx, cy), s * 0.26, s * 0.26)
        for i in range(6):
            ang = i * (math.pi / 3.0)
            p.drawLine(
                QPointF(cx + math.cos(ang) * (s * 0.26), cy + math.sin(ang) * (s * 0.26)),
                QPointF(cx + math.cos(ang) * (s * 0.36), cy + math.sin(ang) * (s * 0.36)),
            )

    elif name == "waveform":
        heights = [0.28, 0.56, 0.82, 0.48, 0.68, 0.32]
        for idx, frac in enumerate(heights):
            x = s * (0.18 + idx * 0.128)
            half = (s * frac) / 2.0
            p.drawLine(QPointF(x, cy - half), QPointF(x, cy + half))

    elif name == "refresh":
        r = s * 0.29
        p.drawArc(QRectF(cx - r, cy - r, r * 2, r * 2), 35 * 16, 290 * 16)
        p.drawLine(QPointF(cx + r * 0.72, cy - r * 0.65), QPointF(cx + r * 0.96, cy - r * 0.22))
        p.drawLine(QPointF(cx + r * 0.72, cy - r * 0.65), QPointF(cx + r * 0.28, cy - r * 0.56))

    elif name == "send":
        plane = QPainterPath()
        plane.moveTo(s * 0.16, s * 0.48)
        plane.lineTo(s * 0.86, s * 0.18)
        plane.lineTo(s * 0.62, s * 0.84)
        plane.lineTo(s * 0.48, s * 0.56)
        plane.closeSubpath()
        p.drawPath(plane)
        p.drawLine(QPointF(s * 0.48, s * 0.56), QPointF(s * 0.86, s * 0.18))

    elif name == "close":
        p.drawLine(QPointF(s * 0.27, s * 0.27), QPointF(s * 0.73, s * 0.73))
        p.drawLine(QPointF(s * 0.73, s * 0.27), QPointF(s * 0.27, s * 0.73))

    elif name == "sparkles":
        star = QPainterPath()
        star.moveTo(cx, s * 0.12)
        star.quadTo(cx, cy, s * 0.88, cy)
        star.quadTo(cx, cy, cx, s * 0.88)
        star.quadTo(cx, cy, s * 0.12, cy)
        star.quadTo(cx, cy, cx, s * 0.12)
        p.setBrush(c)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawPath(star)

    elif name in {"pen", "compose"}:
        body = QPainterPath()
        body.moveTo(s * 0.22, s * 0.78)
        body.lineTo(s * 0.27, s * 0.56)
        body.lineTo(s * 0.69, s * 0.14)
        body.lineTo(s * 0.86, s * 0.31)
        body.lineTo(s * 0.44, s * 0.73)
        body.closeSubpath()
        fill = QColor(c)
        fill.setAlpha(48)
        p.setBrush(fill)
        p.drawPath(body)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawLine(QPointF(s * 0.61, s * 0.22), QPointF(s * 0.78, s * 0.39))

    elif name == "captions":
        p.drawRoundedRect(QRectF(s * 0.14, s * 0.24, s * 0.72, s * 0.52), s * 0.13, s * 0.13)
        p.drawLine(QPointF(s * 0.27, s * 0.44), QPointF(s * 0.54, s * 0.44))
        p.drawLine(QPointF(s * 0.62, s * 0.44), QPointF(s * 0.73, s * 0.44))
        p.drawLine(QPointF(s * 0.27, s * 0.58), QPointF(s * 0.40, s * 0.58))
        p.drawLine(QPointF(s * 0.48, s * 0.58), QPointF(s * 0.73, s * 0.58))

    elif name == "search":
        p.setPen(QPen(c, 1.9, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        r = s * 0.255
        p.drawEllipse(QPointF(s * 0.43, s * 0.43), r, r)
        p.drawLine(QPointF(s * 0.615, s * 0.615), QPointF(s * 0.83, s * 0.83))

    elif name == "clock":
        p.drawEllipse(QPointF(cx, cy), s * 0.34, s * 0.34)
        p.drawLine(QPointF(cx, cy), QPointF(cx, cy - s * 0.19))
        p.drawLine(QPointF(cx, cy), QPointF(cx + s * 0.14, cy + s * 0.08))

    elif name == "math":
        p.drawRoundedRect(QRectF(s * 0.18, s * 0.16, s * 0.64, s * 0.68), s * 0.12, s * 0.12)
        p.drawLine(QPointF(s * 0.33, s * 0.38), QPointF(s * 0.67, s * 0.38))
        p.drawLine(QPointF(s * 0.33, s * 0.56), QPointF(s * 0.67, s * 0.56))
        p.drawLine(QPointF(s * 0.50, s * 0.29), QPointF(s * 0.50, s * 0.47))

    elif name == "currency":
        p.drawEllipse(QPointF(cx, cy), s * 0.36, s * 0.36)
        p.drawLine(QPointF(cx, s * 0.24), QPointF(cx, s * 0.76))
        p.drawArc(QRectF(cx - s * 0.13, s * 0.31, s * 0.26, s * 0.18), 40 * 16, 220 * 16)
        p.drawArc(QRectF(cx - s * 0.13, s * 0.50, s * 0.26, s * 0.18), 220 * 16, 220 * 16)

    elif name == "file":
        doc = QPainterPath()
        doc.moveTo(s * 0.26, s * 0.14)
        doc.lineTo(s * 0.58, s * 0.14)
        doc.lineTo(s * 0.74, s * 0.30)
        doc.lineTo(s * 0.74, s * 0.86)
        doc.lineTo(s * 0.26, s * 0.86)
        doc.closeSubpath()
        p.drawPath(doc)
        p.drawLine(QPointF(s * 0.58, s * 0.14), QPointF(s * 0.58, s * 0.30))
        p.drawLine(QPointF(s * 0.58, s * 0.30), QPointF(s * 0.74, s * 0.30))

    elif name == "app":
        p.drawRoundedRect(QRectF(s * 0.16, s * 0.16, s * 0.28, s * 0.28), s * 0.07, s * 0.07)
        p.drawRoundedRect(QRectF(s * 0.56, s * 0.16, s * 0.28, s * 0.28), s * 0.07, s * 0.07)
        p.drawRoundedRect(QRectF(s * 0.16, s * 0.56, s * 0.28, s * 0.28), s * 0.07, s * 0.07)
        p.drawRoundedRect(QRectF(s * 0.56, s * 0.56, s * 0.28, s * 0.28), s * 0.07, s * 0.07)

    p.end()
    return QIcon(pix)
