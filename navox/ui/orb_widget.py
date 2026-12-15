"""Custom 60 FPS Siri plasma orb and 24-band reactive spectrum visualizer."""

from __future__ import annotations

import ctypes
import math
from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import QWidget

from navox.core.native_bridge import render_orb_native

_STATE_PALETTES: dict[str, tuple[QColor, QColor, QColor]] = {
    "sleep": (QColor(56, 189, 248), QColor(99, 102, 241), QColor(45, 212, 191)),
    "standby": (QColor(45, 190, 255), QColor(110, 90, 255), QColor(30, 230, 210)),
    "connecting": (QColor(90, 140, 255), QColor(150, 90, 255), QColor(60, 210, 255)),
    "listening": (QColor(0, 230, 255), QColor(99, 102, 241), QColor(217, 70, 239)),
    "thinking": (QColor(251, 191, 36), QColor(168, 85, 247), QColor(52, 211, 153)),
    "speaking": (QColor(244, 114, 182), QColor(56, 189, 248), QColor(110, 231, 183)),
    "no_key": (QColor(245, 158, 11), QColor(239, 68, 68), QColor(251, 191, 36)),
    "error": (QColor(244, 63, 94), QColor(249, 115, 22), QColor(217, 70, 239)),
}


class SiriOrbWidget(QWidget):
    """Animated 60 FPS glowing Siri plasma sphere supporting compact and active sizes."""

    clicked = Signal()

    def __init__(self, size: int = 64, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(size, size)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        self._state = "sleep"
        self._phase = 0.0
        self._target_amp = 0.0
        self._smooth_amp = 0.0
        self._buf_img: QImage | None = None
        self._buf_arr = None

        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)

    def set_animating(self, active: bool) -> None:
        if active:
            if not self._timer.isActive():
                self._timer.start()
        elif self._timer.isActive():
            self._timer.stop()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.set_animating(True)

    def hideEvent(self, event) -> None:
        self.set_animating(False)
        super().hideEvent(event)

    def set_orb_size(self, size: int) -> None:
        self.setFixedSize(size, size)
        self.update()

    def set_state(self, state: str) -> None:
        self._state = state if state in _STATE_PALETTES else "standby"

    def set_amplitude(self, level: float) -> None:
        clamped = max(0.0, min(1.0, float(level)))
        self._target_amp = min(1.0, clamped * 3.4)

    def _tick(self) -> None:
        speed = {
            "sleep": 0.020,
            "standby": 0.028,
            "connecting": 0.060,
            "listening": 0.056,
            "thinking": 0.105,
            "speaking": 0.080,
            "no_key": 0.032,
            "error": 0.045,
        }.get(self._state, 0.035)
        self._phase += speed + self._smooth_amp * 0.05
        self._smooth_amp = self._smooth_amp * 0.78 + self._target_amp * 0.22
        self._target_amp *= 0.90
        self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        w = float(self.width())
        h = float(self.height())
        cx, cy = w / 2.0, h / 2.0
        c1, c2, c3 = _STATE_PALETTES.get(self._state, _STATE_PALETTES["standby"])
        iw, ih = self.width(), self.height()
        if self._buf_img is None or self._buf_img.width() != iw or self._buf_img.height() != ih:
            self._buf_img = QImage(iw, ih, QImage.Format.Format_ARGB32_Premultiplied)
            self._buf_arr = (ctypes.c_uint8 * self._buf_img.sizeInBytes()).from_buffer(self._buf_img.bits())
        rgb = lambda q: ((q.red() & 0xFF) << 16) | ((q.green() & 0xFF) << 8) | (q.blue() & 0xFF)
        if self._buf_arr is not None and render_orb_native(
            iw,
            ih,
            self._phase,
            self._smooth_amp,
            self._state == "thinking",
            rgb(c1),
            rgb(c2),
            rgb(c3),
            ctypes.addressof(self._buf_arr),
            self._buf_img.bytesPerLine(),
        ):
            painter.drawImage(0, 0, self._buf_img)
            painter.end()
            return

        breath = 0.5 + 0.5 * math.sin(self._phase * 1.1)
        amp = self._smooth_amp
        core_r = min(w, h) * (0.31 + 0.022 * breath + 0.055 * amp)

        # Ambient outer glow
        halo_r = core_r * (1.58 + 0.24 * amp)
        halo = QRadialGradient(QPointF(cx, cy), halo_r)
        g1 = QColor(c1)
        g1.setAlpha(int(85 + 95 * amp))
        g2 = QColor(c2)
        g2.setAlpha(int(35 + 40 * breath))
        g0 = QColor(c2)
        g0.setAlpha(0)
        halo.setColorAt(0.0, g1)
        halo.setColorAt(0.55, g2)
        halo.setColorAt(1.0, g0)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(halo)
        painter.drawEllipse(QPointF(cx, cy), halo_r, halo_r)

        # Dark glass sphere
        bg = QRadialGradient(QPointF(cx - core_r * 0.28, cy - core_r * 0.28), core_r * 1.35)
        bg.setColorAt(0.0, QColor(36, 46, 82, 240))
        bg.setColorAt(0.65, QColor(14, 18, 34, 246))
        bg.setColorAt(1.0, QColor(7, 9, 18, 252))
        painter.setBrush(bg)
        painter.drawEllipse(QPointF(cx, cy), core_r, core_r)

        # Smooth rotating liquid plasma lobes clipped inside sphere (zero polygonal facets at small sizes)
        painter.save()
        clip = QPainterPath()
        clip.addEllipse(QPointF(cx, cy), core_r * 0.96, core_r * 0.96)
        painter.setClipPath(clip)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Plus)
        painter.setPen(Qt.PenStyle.NoPen)

        colors = [c1, c2, c3, c1]
        for idx, col_base in enumerate(colors):
            ang = self._phase * (1.2 + idx * 0.35) + idx * (math.pi / 2.0)
            orb_dist = core_r * (0.28 + 0.14 * amp)
            ox = cx + math.cos(ang) * orb_dist
            oy = cy + math.sin(ang) * orb_dist
            rad = core_r * (0.68 + 0.18 * amp)
            blob = QRadialGradient(QPointF(ox, oy), rad)
            c_hi = QColor(col_base)
            c_hi.setAlpha(int(175 + 75 * amp))
            c_zero = QColor(col_base)
            c_zero.setAlpha(0)
            blob.setColorAt(0.0, c_hi)
            blob.setColorAt(1.0, c_zero)
            painter.setBrush(blob)
            painter.drawEllipse(QPointF(ox, oy), rad, rad)

        # Specular glass reflection
        spec = QRadialGradient(QPointF(cx - core_r * 0.32, cy - core_r * 0.34), core_r * 0.55)
        spec.setColorAt(0.0, QColor(255, 255, 255, 125))
        spec.setColorAt(1.0, QColor(255, 255, 255, 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(spec)
        painter.drawEllipse(QPointF(cx - core_r * 0.22, cy - core_r * 0.22), core_r * 0.45, core_r * 0.34)
        painter.restore()

        # Rim ring
        rim = QLinearGradient(QPointF(cx - core_r, cy - core_r), QPointF(cx + core_r, cy + core_r))
        rc1, rc2 = QColor(c1), QColor(c2)
        rc1.setAlpha(190)
        rc2.setAlpha(190)
        rim.setColorAt(0.0, rc1)
        rim.setColorAt(1.0, rc2)
        painter.setPen(QPen(rim, max(1.2, core_r * 0.055 + amp * 1.0)))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QPointF(cx, cy), core_r, core_r)

        if self._state == "thinking":
            orbit_r = core_r * 1.18
            painter.setPen(QPen(QColor(251, 191, 36, 195), 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawArc(
                QRectF(cx - orbit_r, cy - orbit_r, orbit_r * 2, orbit_r * 2),
                int((self._phase * 150) % 360) * 16,
                115 * 16,
            )


class SiriSpectrumWidget(QWidget):
    """24-bar symmetric audio equalizer waveform reactive to voice and AI speech."""

    def __init__(self, bars: int = 24, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._bars = bars
        self._values = [0.06] * bars
        self._targets = [0.06] * bars
        self._state = "listening"
        self.setFixedHeight(28)
        self.setMinimumWidth(140)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        self._timer = QTimer(self)
        self._timer.setInterval(20)
        self._timer.timeout.connect(self._tick)

    def set_animating(self, active: bool) -> None:
        if active:
            if not self._timer.isActive():
                self._timer.start()
        elif self._timer.isActive():
            self._timer.stop()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.set_animating(True)

    def hideEvent(self, event) -> None:
        self.set_animating(False)
        super().hideEvent(event)

    def set_state(self, state: str) -> None:
        self._state = state if state in _STATE_PALETTES else "standby"

    def set_spectrum(self, bars_data: list[float]) -> None:
        if not bars_data:
            return
        src_len = len(bars_data)
        if src_len == self._bars:
            for i in range(self._bars):
                self._targets[i] = max(0.08, min(1.0, float(bars_data[i])))
            return
        for i in range(self._bars):
            i0 = int((i * src_len) / self._bars)
            i1 = max(i0 + 1, int(((i + 1) * src_len) / self._bars))
            peak = max(float(bars_data[k]) for k in range(i0, min(src_len, i1)))
            self._targets[i] = max(0.08, min(1.0, peak))

    def _tick(self) -> None:
        for i in range(self._bars):
            cur = self._values[i]
            tgt = self._targets[i]
            rate = 0.56 if tgt > cur else 0.22
            self._values[i] = cur + (tgt - cur) * rate
            self._targets[i] = max(0.06, self._targets[i] * 0.84)
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w = float(self.width())
        h = float(self.height())
        c1, c2, _ = _STATE_PALETTES.get(self._state, _STATE_PALETTES["listening"])

        step = w / float(self._bars)
        bar_w = max(2.2, step * 0.52)
        grad = QLinearGradient(0, 0, w, 0)
        grad.setColorAt(0.0, c1)
        grad.setColorAt(0.5, c2)
        grad.setColorAt(1.0, c1)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(grad)

        for idx, val in enumerate(self._values):
            bh = max(3.0, val * (h - 4.0))
            x = idx * step + (step - bar_w) / 2.0
            y = (h - bh) / 2.0
            painter.drawRoundedRect(QRectF(x, y, bar_w, bh), bar_w / 2.0, bar_w / 2.0)
