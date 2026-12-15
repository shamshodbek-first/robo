"""Apple Intelligence Screen Edge Aura: click-through animated perimeter bezel glow."""

from __future__ import annotations

import ctypes
import math
import time

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QConicalGradient,
    QGuiApplication,
    QImage,
    QLinearGradient,
    QPainter,
    QPen,
    QRegion,
)
from PySide6.QtWidgets import QWidget

from navox.core.native_bridge import (
    ANCHOR_BOTTOM,
    ANCHOR_LEFT,
    ANCHOR_RIGHT,
    ANCHOR_TOP,
    KB_NONE,
    LAYER_OVERLAY,
    configure_layer_window,
    is_wayland_session,
    render_aura_native,
    set_layer_blur,
    set_layer_mask_frame,
)
from navox.ui.orb_widget import _STATE_PALETTES


class ScreenEdgeAuraOverlay(QWidget):
    """Full-screen click-through overlay painting a subtle Apple-Intelligence monitor-edge glow."""

    def __init__(self, enabled: bool = True, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._enabled = bool(enabled)
        self._state = "sleep"
        self._phase = 0.0
        self._amp = 0.0
        self._target_amp = 0.0
        self._vis = 0.0
        self._target_vis = 0.0
        self._preview_until = 0.0
        self._mask_thickness = 46
        self._buf_img: QImage | None = None
        self._buf_arr = None

        self.setWindowTitle("Navox Screen Aura")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | (Qt.WindowType.Window if is_wayland_session() else Qt.WindowType.Tool)
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self._ls_ready = False

        self._timer = QTimer(self)
        self._timer.setInterval(24)
        self._timer.timeout.connect(self._tick)

        self.sync_to_screen()
        self.hide()

    @property
    def is_aura_enabled(self) -> bool:
        return self._enabled

    def sync_to_screen(self) -> None:
        screen = QGuiApplication.primaryScreen()
        geo = screen.geometry() if screen is not None else QRectF(0, 0, 1920, 1080).toRect()
        if self.geometry() != geo:
            self.setGeometry(geo)
        if is_wayland_session() and not self._ls_ready:
            self._ls_ready = configure_layer_window(
                self,
                layer=LAYER_OVERLAY,
                anchors=ANCHOR_TOP | ANCHOR_BOTTOM | ANCHOR_LEFT | ANCHOR_RIGHT,
                margins=(0, 0, 0, 0),
                keyboard=KB_NONE,
                exclusive_zone=-1,
                scope="navox-aura",
            )
        self._update_input_mask()

    def _update_input_mask(self) -> None:
        if self.width() <= self._mask_thickness * 2 or self.height() <= self._mask_thickness * 2:
            return
        if is_wayland_session() and set_layer_mask_frame(self, self.width(), self.height(), self._mask_thickness):
            return
        outer = QRegion(self.rect())
        inner = QRegion(
            self.rect().adjusted(
                self._mask_thickness,
                self._mask_thickness,
                -self._mask_thickness,
                -self._mask_thickness,
            )
        )
        self.setMask(outer.subtracted(inner))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_input_mask()

    def set_enabled(self, enabled: bool, preview: bool = True) -> None:
        self._enabled = bool(enabled)
        if self._enabled and preview:
            self._preview_until = max(self._preview_until, time.monotonic() + 2.2)
            self._target_amp = max(self._target_amp, 0.55)
        self._refresh_visibility()

    def set_state(self, state: str) -> None:
        self._state = state or "sleep"
        if self._state in {"listening", "thinking", "speaking", "connecting"}:
            self._target_amp = max(self._target_amp, 0.32 if self._state != "speaking" else 0.52)
        self._refresh_visibility()

    def set_amplitude(self, level: float) -> None:
        if not self._enabled:
            return
        val = max(0.0, min(1.0, float(level)))
        if val > 0.01:
            self._target_amp = max(self._target_amp, val)

    def _should_show(self) -> bool:
        if not self._enabled:
            return False
        if time.monotonic() < self._preview_until:
            return True
        return self._state != "sleep"

    def _refresh_visibility(self) -> None:
        want = self._should_show()
        self._target_vis = 1.0 if want else 0.0
        if want:
            self.sync_to_screen()
            if not self.isVisible():
                self._vis = max(self._vis, 0.08)
                self.show()
                set_layer_blur(self, False)
            if not self._timer.isActive():
                self._timer.start()
        elif self.isVisible() and not self._timer.isActive():
            self._timer.start()

    def _tick(self) -> None:
        if self._enabled and self._preview_until > 0.0 and time.monotonic() >= self._preview_until and self._state == "sleep":
            self._preview_until = 0.0
            self._target_vis = 0.0

        self._vis += (self._target_vis - self._vis) * 0.16
        self._amp += (self._target_amp - self._amp) * 0.22
        self._target_amp *= 0.90

        if self._state == "speaking":
            speed = 2.6 + self._amp * 4.2
        elif self._state in {"listening", "thinking", "connecting"}:
            speed = 1.9 + self._amp * 2.4
        else:
            speed = 1.1

        self._phase = (self._phase + speed) % 360.0

        if self._target_vis <= 0.01 and self._vis <= 0.015:
            self._vis = 0.0
            self._timer.stop()
            self.hide()
            return
        self.update()

    def hideEvent(self, event) -> None:
        if self._target_vis <= 0.01:
            self._timer.stop()
        super().hideEvent(event)

    def closeEvent(self, event) -> None:
        self._timer.stop()
        super().closeEvent(event)

    def paintEvent(self, event) -> None:
        del event
        if self._vis <= 0.01:
            return

        rect = QRectF(self.rect())
        if rect.width() < 64 or rect.height() < 64:
            return

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setBrush(Qt.BrushStyle.NoBrush)

        palette_key = "standby" if self._state == "sleep" else self._state
        c1, c2, c3 = _STATE_PALETTES.get(palette_key, _STATE_PALETTES["standby"])

        iw, ih = self.width(), self.height()
        if self._buf_img is None or self._buf_img.width() != iw or self._buf_img.height() != ih:
            self._buf_img = QImage(iw, ih, QImage.Format.Format_ARGB32_Premultiplied)
            self._buf_arr = (ctypes.c_uint8 * self._buf_img.sizeInBytes()).from_buffer(self._buf_img.bits())
        state_code = 2 if self._state == "speaking" else (1 if self._state == "listening" else (3 if self._state in {"thinking", "connecting"} else 0))
        rgb = lambda q: ((q.red() & 0xFF) << 16) | ((q.green() & 0xFF) << 8) | (q.blue() & 0xFF)
        if self._buf_arr is not None and render_aura_native(
            iw,
            ih,
            self._mask_thickness,
            self._phase,
            self._amp,
            self._vis,
            state_code,
            rgb(c1),
            rgb(c2),
            rgb(c3),
            ctypes.addressof(self._buf_arr),
            self._buf_img.bytesPerLine(),
        ):
            p.drawImage(0, 0, self._buf_img)
            p.end()
            return

        amp = max(0.0, min(1.0, self._amp))
        breathe = 0.88 + 0.12 * math.sin(math.radians(self._phase * 1.4))
        if self._state == "speaking":
            intensity = min(1.0, (0.82 + amp * 0.25) * breathe)
        elif self._state == "listening":
            intensity = min(1.0, (0.72 + amp * 0.30) * breathe)
        elif self._state in {"thinking", "connecting"}:
            intensity = min(1.0, 0.78 * breathe)
        else:
            intensity = min(1.0, (0.64 + amp * 0.32) * breathe)

        intensity *= self._vis
        center = rect.center()
        w, h = rect.width(), rect.height()
        wash = 36.0 + amp * 12.0

        # Smooth Apple Intelligence chromatic inward wash on all 4 physical screen edges
        p.setPen(Qt.PenStyle.NoPen)
        edge_specs = (
            (QRectF(0, 0, w, wash), (0.0, 0.0), (0.0, wash), c1),
            (QRectF(0, h - wash, w, wash), (0.0, h), (0.0, h - wash), c2),
            (QRectF(0, 0, wash, h), (0.0, 0.0), (wash, 0.0), c3),
            (QRectF(w - wash, 0, wash, h), (w, 0.0), (w - wash, 0.0), c1),
        )
        for er, p0, p1, col in edge_specs:
            lg = QLinearGradient(p0[0], p0[1], p1[0], p1[1])
            c_hi = QColor(col)
            c_hi.setAlpha(max(12, min(165, int(115 * intensity))))
            c_mid = QColor(c2)
            c_mid.setAlpha(max(4, min(95, int(48 * intensity))))
            c_zero = QColor(col)
            c_zero.setAlpha(0)
            lg.setColorAt(0.0, c_hi)
            lg.setColorAt(0.42, c_mid)
            lg.setColorAt(1.0, c_zero)
            p.setBrush(lg)
            p.drawRect(er)

        # Saturated chromatic Apple Siri rim rings hugging display bezel
        p.setBrush(Qt.BrushStyle.NoBrush)
        layers = (
            (1.0, 30.0 + amp * 12.0, 68, self._phase, 8.0),
            (1.0, 17.0 + amp * 7.0, 128, self._phase * 1.04, 10.0),
            (0.8, 8.0 + amp * 3.0, 195, -self._phase * 0.72, 12.0),
            (0.5, 3.0, 250, self._phase, 8.0),
        )
        for inset, width, alpha_base, angle, corner_r in layers:
            alpha = max(8, min(255, int(alpha_base * intensity)))
            grad = QConicalGradient(center, angle)
            for pos, col in ((0.0, c1), (0.33, c2), (0.67, c3), (1.0, c1)):
                c = QColor(col)
                c.setAlpha(alpha)
                grad.setColorAt(pos, c)
            p.setPen(QPen(grad, width))
            p.drawRoundedRect(rect.adjusted(inset, inset, -inset, -inset), corner_r, corner_r)

        p.end()
