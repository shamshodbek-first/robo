"""Minimal Top-Right Apple-Siri-inspired transparent glass HUD (no settings/tool clutter)."""

from __future__ import annotations

import math
import os
import shutil
import subprocess
import sys
import threading
import time
from typing import Callable

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
    Slot,
)
from PySide6.QtGui import (
    QAction,
    QColor,
    QConicalGradient,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QAbstractScrollArea,
    QApplication,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from navox.config import PROJECT_ROOT, NavoxConfig
from navox.core.app_intents import AppIntentsEngine
from navox.core.memory import MemoryEngine
from navox.core.native_bridge import (
    ANCHOR_LEFT,
    ANCHOR_TOP,
    KB_NONE,
    KB_ON_DEMAND,
    LAYER_OVERLAY,
    configure_layer_window,
    is_wayland_session,
    move_layer_window,
    set_layer_blur,
)
from navox.core.spotlight import SpotlightEngine
from navox.core.system_profiler import SystemProfiler
from navox.ui.icons import make_icon
from navox.ui.orb_widget import SiriOrbWidget, SiriSpectrumWidget, _STATE_PALETTES
from navox.ui.rich_cards import (
    LiveTimersWidget,
    build_clock_card,
    build_images_card,
    build_reminders_card,
    build_sources_card,
    build_spotlight_hero_card,
    build_telemetry_card,
    build_weather_card,
)

_DEFAULT_PLACEHOLDER = "Search or ask Navox..."


_STATE_LABELS = {
    "sleep": "Sleep",
    "standby": "Ready",
    "connecting": "Connecting",
    "listening": "Listening",
    "thinking": "Working",
    "speaking": "Speaking",
    "no_key": "API Key",
    "error": "Error",
}


class _StatePillLabel(QLabel):
    """Compact status pill with an integrated spinning indicator for connecting/working states."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._spinning = False
        self._spin_angle = 0.0
        self._spin_color = QColor("#ddd6fe")

    def set_spinner(self, active: bool, color: str | None = None) -> None:
        self._spinning = active
        if color:
            self._spin_color = QColor(color)
        self.update()

    def step_spinner(self) -> None:
        if not self._spinning:
            return
        self._spin_angle = (self._spin_angle + 9.0) % 360.0
        self.update()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if not self._spinning:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        cx = 13.0
        cy = self.height() / 2.0
        r = 4.2
        track_pen = QPen(QColor(self._spin_color.red(), self._spin_color.green(), self._spin_color.blue(), 55), 1.5)
        p.setPen(track_pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QRectF(cx - r, cy - r, r * 2, r * 2))

        arc_pen = QPen(self._spin_color, 1.7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        p.setPen(arc_pen)
        p.drawArc(QRectF(cx - r, cy - r, r * 2, r * 2), int(-self._spin_angle * 16), -235 * 16)
        p.end()


def _build_tray_icon() -> QIcon:
    pix = QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    grad = QRadialGradient(32, 32, 28)
    grad.setColorAt(0.0, QColor(90, 235, 255))
    grad.setColorAt(0.55, QColor(95, 110, 255))
    grad.setColorAt(1.0, QColor(15, 20, 40, 0))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(grad)
    p.drawEllipse(4, 4, 56, 56)
    p.end()
    return QIcon(pix)


_SPOTLIGHT_ICONS: dict[str, tuple[str, str, str]] = {
    "currency": ("currency", "#fbbf24", "rgba(251, 191, 36, 36)"),
    "math": ("math", "#fb7185", "rgba(251, 113, 133, 34)"),
    "unit": ("sliders", "#34d399", "rgba(52, 211, 153, 34)"),
    "clock": ("clock", "#38bdf8", "rgba(56, 189, 248, 34)"),
    "app": ("app", "#60a5fa", "rgba(96, 165, 250, 32)"),
    "command": ("sliders", "#fb923c", "rgba(251, 146, 60, 34)"),
    "file": ("file", "#94a3b8", "rgba(148, 163, 184, 30)"),
    "ai": ("sparkles", "#e879f9", "rgba(232, 121, 249, 34)"),
}


class _SpotlightRow(QFrame):
    """Raycast / Apple Spotlight style multi-column result row with native app icons."""

    activated = Signal(dict)

    @staticmethod
    def _resolve_native_pixmap(icon_path: str, icon_name: str, px: int = 24) -> QPixmap | None:
        if icon_path:
            pm = QPixmap(icon_path)
            if not pm.isNull():
                return pm.scaled(px, px, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        if icon_name:
            qicon = QIcon.fromTheme(icon_name)
            if not qicon.isNull():
                pm = qicon.pixmap(px, px)
                if not pm.isNull():
                    return pm
        return None

    def __init__(self, item: dict, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.item = item
        self._selected = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(52)

        row = QHBoxLayout(self)
        row.setContentsMargins(10, 6, 12, 6)
        row.setSpacing(12)

        kind = str(item.get("kind") or "ai")
        icon_name, fg_hex, bg_rgba = _SPOTLIGHT_ICONS.get(kind, _SPOTLIGHT_ICONS["ai"])
        native_pm = self._resolve_native_pixmap(str(item.get("icon_path") or ""), str(item.get("icon_name") or ""), px=24)

        badge_box = QLabel()
        badge_box.setFixedSize(32, 32)
        badge_box.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if native_pm is not None:
            badge_box.setPixmap(native_pm)
            badge_box.setStyleSheet(
                "background-color: rgba(255,255,255,14); border: 1px solid rgba(255,255,255,24); border-radius: 9px;"
            )
        else:
            badge_box.setPixmap(make_icon(icon_name, fg_hex, 16).pixmap(16, 16))
            badge_box.setStyleSheet(
                f"background-color: {bg_rgba}; border: 1px solid rgba(255,255,255,26); border-radius: 9px;"
            )

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(2)
        title_lbl = QLabel(str(item.get("title") or ""))
        title_lbl.setStyleSheet(
            "font-size: 13.5px; font-weight: 600; color: #ffffff; border: none; background: transparent;"
        )
        sub_txt = str(item.get("subtitle") or "")
        sub_lbl = QLabel(sub_txt)
        sub_lbl.setStyleSheet("font-size: 11.5px; font-weight: 400; color: #cbd5e1; border: none; background: transparent;")
        text_col.addWidget(title_lbl)
        if sub_txt:
            text_col.addWidget(sub_lbl)

        tag_txt = str(item.get("badge") or kind.title())
        self._tag_lbl = QLabel(tag_txt)
        self._tag_lbl.setFixedHeight(22)
        self._tag_lbl.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._tag_lbl.setStyleSheet(
            "font-size: 10.5px; font-weight: 600; color: #cbd5e1; "
            "background-color: rgba(255,255,255,18); border: 1px solid rgba(255,255,255,28); "
            "border-radius: 8px; padding: 0px 9px;"
        )
        self._ret_lbl = QLabel("↵")
        self._ret_lbl.setStyleSheet("font-size: 12px; font-weight: 700; color: #7dd3fc; border: none; background: transparent;")
        self._ret_lbl.setVisible(False)

        row.addWidget(badge_box, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addLayout(text_col, 1)
        row.addWidget(self._tag_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self._ret_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        self.set_selected(False)

    def set_selected(self, selected: bool) -> None:
        self._selected = selected
        self._ret_lbl.setVisible(selected)
        if selected:
            self.setStyleSheet(
                "_SpotlightRow { background-color: rgba(255, 255, 255, 24); "
                "border: 1px solid rgba(125, 211, 252, 95); border-radius: 11px; }"
            )
        else:
            self.setStyleSheet(
                "_SpotlightRow { background-color: transparent; "
                "border: 1px solid transparent; border-radius: 11px; }"
                "_SpotlightRow:hover { background-color: rgba(255, 255, 255, 13); }"
            )

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.activated.emit(self.item)
            event.accept()
            return
        super().mousePressEvent(event)


_GLASS_INNER_CSS = """
QLabel {
    color: #f8fafc;
    background: transparent;
    border: none;
    font-family: 'Noto Sans', 'Inter', 'SF Pro Text', sans-serif;
}
QPushButton {
    background-color: transparent;
    color: #e2e8f0;
    border: none;
    border-radius: 9px;
    padding: 3px 6px;
    font-size: 11.5px;
    font-weight: 600;
    outline: none;
}
QPushButton:hover {
    background-color: rgba(255, 255, 255, 22);
}
QPushButton:pressed {
    background-color: rgba(56, 189, 248, 48);
}
QLineEdit#promptInput {
    background: transparent;
    color: #ffffff;
    border: none;
    padding: 5px 3px;
    font-family: 'Noto Sans', 'Inter', 'SF Pro Text', sans-serif;
    font-size: 15px;
    font-weight: 500;
}
QScrollArea {
    border: none;
    background: transparent;
}
QScrollBar:vertical {
    background: transparent;
    width: 4px;
    margin: 2px 0;
}
QScrollBar::handle:vertical {
    background: rgba(148, 163, 184, 95);
    border-radius: 2px;
    min-height: 20px;
}
QScrollBar::handle:vertical:hover {
    background: rgba(125, 211, 252, 165);
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    height: 0px;
    background: transparent;
}
"""


def _paint_glass_capsule(
    p: QPainter,
    card_rect: QRectF,
    radius: float,
    rim_pen: QPen,
) -> QPainterPath:
    """Render floating shadow, liquid obsidian-glass backdrop, specular sheen, and inner/outer rim."""
    card_path = QPainterPath()
    card_path.addRoundedRect(card_rect, radius, radius)

    p.setBrush(Qt.BrushStyle.NoBrush)
    for spread, alpha in ((5.5, 18), (3.0, 28)):
        shadow_rect = card_rect.adjusted(-spread, -spread + 1.5, spread, spread + 2.5)
        p.setPen(QPen(QColor(4, 8, 20, alpha), spread * 1.1))
        p.drawRoundedRect(shadow_rect, radius + spread, radius + spread)

    p.save()
    p.setClipPath(card_path)
    frosted = is_wayland_session()
    a0, a1, a2 = (164, 174, 168) if frosted else (244, 248, 246)
    glass = QLinearGradient(card_rect.topLeft(), card_rect.bottomRight())
    glass.setColorAt(0.0, QColor(20, 27, 44, a0))
    glass.setColorAt(0.45, QColor(12, 16, 30, a1))
    glass.setColorAt(1.0, QColor(16, 22, 38, a2))
    p.fillPath(card_path, glass)

    sheen = QLinearGradient(card_rect.topLeft(), QPointF(card_rect.left(), card_rect.top() + card_rect.height() * 0.44))
    sheen.setColorAt(0.0, QColor(255, 255, 255, 34 if frosted else 24))
    sheen.setColorAt(0.45, QColor(255, 255, 255, 10 if frosted else 7))
    sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
    p.fillPath(card_path, sheen)

    top_glow = QRadialGradient(QPointF(card_rect.left() + card_rect.width() * 0.16, card_rect.top()), card_rect.width() * 0.55)
    top_glow.setColorAt(0.0, QColor(255, 255, 255, 26 if frosted else 20))
    top_glow.setColorAt(1.0, QColor(255, 255, 255, 0))
    p.fillPath(card_path, top_glow)
    p.restore()

    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(rim_pen)
    p.drawRoundedRect(card_rect.adjusted(0.65, 0.65, -0.65, -0.65), radius - 0.65, radius - 0.65)

    inner_rim = QLinearGradient(card_rect.topLeft(), card_rect.bottomRight())
    inner_rim.setColorAt(0.0, QColor(255, 255, 255, 82 if frosted else 62))
    inner_rim.setColorAt(0.5, QColor(255, 255, 255, 24 if frosted else 18))
    inner_rim.setColorAt(1.0, QColor(255, 255, 255, 48 if frosted else 40))
    p.setPen(QPen(inner_rim, 0.9))
    p.drawRoundedRect(card_rect.adjusted(1.8, 1.8, -1.8, -1.8), radius - 1.8, radius - 1.8)
    return card_path


class _HudDrawerWindow(QWidget):
    """Detached floating bottom glass capsule for Spotlight, Cards, Timers, Captions & Chat."""

    def __init__(self, glow_margin: int = 12, width: int = 640) -> None:
        super().__init__(None)
        self._glow_margin = glow_margin
        self._top_margin = 6
        self._ls_ready = False
        self._screen_geo = QRect(0, 0, width, 96)
        self._fade_anim: QVariantAnimation | None = None
        self._fade_progress = 1.0
        self._fade_snap: QPixmap | None = None

        self.setWindowTitle("Navox Results")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | (Qt.WindowType.Window if is_wayland_session() else Qt.WindowType.Tool)
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFixedWidth(width)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(self._glow_margin, self._top_margin, self._glow_margin, self._glow_margin)
        outer.setSpacing(0)

        self.panel_card = QFrame()
        self.panel_card.setObjectName("siriPanelGlass")
        self.panel_card.setStyleSheet("QFrame#siriPanelGlass { background: transparent; border: none; }\n" + _GLASS_INNER_CSS)
        self.root = QVBoxLayout(self.panel_card)
        self.root.setContentsMargins(14, 10, 14, 10)
        self.root.setSpacing(7)
        self.root.setAlignment(Qt.AlignmentFlag.AlignTop)
        outer.addWidget(self.panel_card)
        self.hide()

    def _stop_fade_anim(self) -> None:
        if self._fade_anim is not None:
            self._fade_anim.stop()
            self._fade_anim = None
        self._fade_progress = 1.0
        self._fade_snap = None
        if self.panel_card.graphicsEffect() is not None:
            self.panel_card.setGraphicsEffect(None)

    def _sync_blur(self, enabled: bool) -> None:
        if not is_wayland_session():
            return
        if not enabled:
            set_layer_blur(self, False)
            return
        rect = (
            self._glow_margin,
            self._top_margin,
            max(20, self.width() - 2 * self._glow_margin),
            max(20, self.height() - self._top_margin - self._glow_margin),
        )
        set_layer_blur(self, True, rect=rect, radius=20)

    def fade_hide(self) -> None:
        """Smoothly fade and tuck the detached panel capsule out instead of snapping shut."""
        if not self.isVisible():
            return
        self._sync_blur(False)
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            self.hide()
            return
        self._stop_fade_anim()
        self._fade_snap = self.panel_card.grab()
        fx = QGraphicsOpacityEffect(self.panel_card)
        fx.setOpacity(0.0)
        self.panel_card.setGraphicsEffect(fx)
        self._fade_progress = 1.0

        anim = QVariantAnimation(self)
        anim.setDuration(165)
        anim.setStartValue(1.0)
        anim.setEndValue(0.0)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        def _tick(val) -> None:
            self._fade_progress = float(val)
            self.update()

        def _done() -> None:
            self._fade_anim = None
            self._fade_progress = 1.0
            self._fade_snap = None
            if self.panel_card.graphicsEffect() is not None:
                self.panel_card.setGraphicsEffect(None)
            self.hide()

        anim.valueChanged.connect(_tick)
        anim.finished.connect(_done)
        self._fade_anim = anim
        anim.start()

    def sync_position(self, x: int, y: int) -> None:
        self._screen_geo.moveTo(x, y)
        if is_wayland_session():
            if self._ls_ready:
                move_layer_window(self, x, y, 0, 0)
        else:
            self.move(x, y)

    def sync_geometry(self, x: int, y: int, should_show: bool) -> None:
        if not should_show:
            if self.isVisible() and self._fade_anim is None:
                self.hide()
            return
        self._stop_fade_anim()
        if self.panel_card.layout():
            self.panel_card.layout().invalidate()
            self.panel_card.layout().activate()
        self.panel_card.adjustSize()
        if self.layout():
            self.layout().invalidate()
            self.layout().activate()
        target_h = max(48, self.panel_card.sizeHint().height() + self._top_margin + self._glow_margin)
        size_changed = (
            target_h != self.height()
            or self.minimumHeight() != target_h
            or self.maximumHeight() != target_h
        )
        if size_changed:
            self.setFixedSize(self.width(), target_h)
            self.resize(self.width(), target_h)
        prev = self._screen_geo
        self._screen_geo = QRect(x, y, self.width(), target_h)
        if is_wayland_session():
            if not self._ls_ready:
                self._ls_ready = configure_layer_window(
                    self,
                    layer=LAYER_OVERLAY,
                    anchors=ANCHOR_TOP | ANCHOR_LEFT,
                    margins=(x, y, 0, 0),
                    keyboard=KB_NONE,
                    exclusive_zone=-1,
                    scope="navox-hud-panel",
                )
            elif size_changed or prev.x() != x or prev.y() != y:
                move_layer_window(self, x, y, 0, 0)
        elif prev.x() != x or prev.y() != y:
            self.move(x, y)
        if not self.isVisible():
            self.show()
            if is_wayland_session():
                move_layer_window(self, x, y, 0, 0)
                self._sync_blur(True)
        elif size_changed and is_wayland_session():
            self._sync_blur(True)

    def hideEvent(self, event) -> None:
        self._stop_fade_anim()
        self._sync_blur(False)
        super().hideEvent(event)

    def paintEvent(self, event) -> None:
        del event
        card_rect = QRectF(self.panel_card.geometry())
        if card_rect.width() < 20 or card_rect.height() < 20:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        fading = self._fade_snap is not None and (
            self._fade_progress < 0.999 or (self._fade_anim is not None and self._fade_anim.state() == QVariantAnimation.State.Running)
        )
        if fading:
            t = max(0.0, min(1.0, self._fade_progress))
            sx = 0.92 + 0.08 * t
            sy = 0.86 + 0.14 * t
            pivot = QPointF(card_rect.center().x(), card_rect.top())
            p.save()
            p.setOpacity(t)
            p.translate(pivot)
            p.scale(sx, sy)
            p.translate(-pivot)
        rim = QPen(QColor(148, 163, 184, 72), 1.2)
        card_path = _paint_glass_capsule(p, card_rect, 20.0, rim)
        if fading:
            if self._fade_snap is not None:
                p.save()
                p.setClipPath(card_path)
                p.drawPixmap(card_rect, self._fade_snap, QRectF(self._fade_snap.rect()))
                p.restore()
            p.restore()
        p.end()


class NavoxHudWindow(QWidget):
    """Minimal see-through rounded glass Siri HUD; settings & shutdown live in Navox Control."""

    state_signal = Signal(str)
    transcript_signal = Signal(str, str, bool)
    tool_signal = Signal(str, str)
    rich_card_signal = Signal(dict)
    timers_changed_signal = Signal(list)
    error_signal = Signal(str)
    mic_level_signal = Signal(float)
    out_level_signal = Signal(float)
    spectrum_signal = Signal(str, list)
    live_vision_signal = Signal(bool)
    mic_device_signal = Signal(str)
    clear_cards_signal = Signal()
    clear_chat_signal = Signal()
    captions_control_signal = Signal(str)
    confirm_request_signal = Signal(str, str, object)

    send_text_requested = Signal(str)
    spotlight_action_requested = Signal(str, str)
    replace_text_requested = Signal(str)
    wake_requested = Signal()
    sleep_requested = Signal()
    power_off_requested = Signal()
    toggle_mic_requested = Signal()
    toggle_aura_requested = Signal()
    toggle_pomodoro_requested = Signal()
    toggle_live_vision_requested = Signal()
    capture_screen_requested = Signal()
    compose_requested = Signal()
    user_activity_signal = Signal()

    def __init__(
        self,
        config: NavoxConfig,
        get_timers_fn: Callable[[], list[dict]] | None = None,
        on_timer_pause: Callable[[int], None] | None = None,
        on_timer_cancel: Callable[[int], None] | None = None,
        on_open_control: Callable[[], None] | None = None,
        profiler: SystemProfiler | None = None,
        memory: MemoryEngine | None = None,
        intents: AppIntentsEngine | None = None,
        auto_wake_on_timers: bool = True,
    ) -> None:
        super().__init__()
        self.config = config
        self._memory = memory
        self._get_timers_fn = get_timers_fn or (lambda: [])
        self._on_timer_pause = on_timer_pause or (lambda _tid: None)
        self._on_timer_cancel = on_timer_cancel or (lambda _tid: None)
        self._on_open_control = on_open_control
        self._spotlight = SpotlightEngine(
            profiler=profiler or SystemProfiler(),
            memory=memory,
            intents=intents,
            developer_mode=bool(getattr(config, "developer_mode_enabled", False)),
        )
        self._spotlight_items: list[dict] = []
        self._spotlight_buttons: list[QPushButton] = []
        self._spotlight_selected_idx = 0

        self._sleeping = True
        self._chat_open = False
        self._captions_on = False
        self._mic_enabled = True
        self._aura_enabled = bool(config.screen_aura_enabled)
        self._live_vision_on = False
        self._has_active_timers = False
        self._auto_wake_on_timers = bool(auto_wake_on_timers)
        self._tool_running = False
        self._modal_open = False
        self._was_activated = False
        self._current_state = "sleep"
        self._focus_grace_until = 0.0
        self._last_ui_activity_at = time.monotonic()
        self._compose_mode = False
        self._drag_pos: QPoint | None = None
        self._partial_label: QLabel | None = None
        self._partial_role = ""
        self._fade_anim: QPropertyAnimation | None = None
        self._pos_anim: QPropertyAnimation | None = None
        self._open_anim: QVariantAnimation | None = None
        self._open_progress = 1.0
        self._open_snap: QPixmap | None = None
        self._closing_anim = False
        self._glow_margin = 12
        self._edge_phase = 0.0
        self._edge_amp = 0.0
        self._edge_target_amp = 0.0
        self._screen_geo = QRect(0, 0, 640, 84)
        self._ls_ready = False

        self.setWindowTitle(f"{config.assistant_name}")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | (Qt.WindowType.Window if is_wayland_session() else Qt.WindowType.Tool)
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedWidth(640)

        self._glow_timer = QTimer(self)
        self._glow_timer.setInterval(20)
        self._glow_timer.timeout.connect(self._tick_edge_glow)

        self._focus_loss_timer = QTimer(self)
        self._focus_loss_timer.setSingleShot(True)
        self._focus_loss_timer.setInterval(140)
        self._focus_loss_timer.timeout.connect(self._check_focus_loss_sleep)

        self._build_ui()
        self.panel_win.installEventFilter(self)
        self._setup_tray()
        self._connect_signals()
        self._anchor_top_center()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(self._glow_margin, self._glow_margin, self._glow_margin, self._glow_margin)
        outer.setSpacing(0)

        self.card = QFrame()
        self.card.setObjectName("siriGlass")
        self.card.setStyleSheet("QFrame#siriGlass { background: transparent; border: none; }\n" + _GLASS_INNER_CSS)

        root = QVBoxLayout(self.card)
        root.setContentsMargins(14, 9, 14, 9)
        root.setSpacing(0)
        root.setAlignment(Qt.AlignmentFlag.AlignTop)

        # Fixed-height top capsule prevents search input jitter when Spotlight results expand/shrink
        self.top_bar_host = QWidget()
        self.top_bar_host.setFixedHeight(44)
        self.top_bar_host.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        top_bar = QHBoxLayout(self.top_bar_host)
        top_bar.setContentsMargins(2, 1, 2, 1)
        top_bar.setSpacing(9)

        self.orb = SiriOrbWidget(size=36)
        self.orb.clicked.connect(self.toggle_mic_requested.emit)

        search_icon = QLabel()
        search_icon.setFixedSize(18, 18)
        search_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        search_icon.setPixmap(make_icon("search", "#94a3b8", 17).pixmap(17, 17))

        self.input_edit = QLineEdit()
        self.input_edit.setObjectName("promptInput")
        self.input_edit.setPlaceholderText(_DEFAULT_PLACEHOLDER)
        self.input_edit.textChanged.connect(self._on_spotlight_query_changed)
        self.input_edit.returnPressed.connect(self._on_spotlight_enter)
        self.input_edit.installEventFilter(self)

        self.spectrum = SiriSpectrumWidget(bars=12)
        self.spectrum.setFixedSize(62, 24)

        self.state_badge = _StatePillLabel(_STATE_LABELS["standby"])
        self.state_badge.setFixedHeight(20)
        self.state_badge.setFixedWidth(96)
        self.state_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.state_badge.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._apply_state_badge_style("standby")

        self.mic_btn = QPushButton()
        self.mic_btn.setIcon(make_icon("mic", "#7dd3fc", 15))
        self.mic_btn.setIconSize(QSize(15, 15))
        self.mic_btn.setFixedSize(26, 26)
        self.mic_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.mic_btn.setToolTip("Toggle microphone")
        self.mic_btn.clicked.connect(self.toggle_mic_requested.emit)

        self.aura_btn = QPushButton()
        self.aura_btn.setFixedSize(26, 26)
        self.aura_btn.setIconSize(QSize(14, 14))
        self.aura_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.aura_btn.setToolTip("Toggle Screen Edge Aura")
        self.aura_btn.clicked.connect(self.toggle_aura_requested.emit)

        self.captions_btn = QPushButton()
        self.captions_btn.setIcon(make_icon("captions", "#94a3b8", 15))
        self.captions_btn.setIconSize(QSize(15, 15))
        self.captions_btn.setFixedSize(26, 26)
        self.captions_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.captions_btn.setToolTip("Toggle live captions")
        self.captions_btn.clicked.connect(self.toggle_captions)

        self.control_btn = QPushButton()
        self.control_btn.setIcon(make_icon("sliders", "#94a3b8", 14))
        self.control_btn.setIconSize(QSize(14, 14))
        self.control_btn.setFixedSize(26, 26)
        self.control_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.control_btn.setToolTip("Open Navox Control Center (Power & Wake Word)")
        self.control_btn.clicked.connect(lambda: self._launch_control_center(focus=False))

        self.send_btn = QPushButton()
        self.send_btn.setIcon(make_icon("send", "#7dd3fc", 14))
        self.send_btn.setIconSize(QSize(14, 14))
        self.send_btn.setFixedSize(26, 26)
        self.send_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.send_btn.setToolTip("Send to Navox AI")
        self.send_btn.clicked.connect(self._on_submit_text)

        for btn in (self.mic_btn, self.aura_btn, self.captions_btn, self.control_btn, self.send_btn):
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        top_bar.addWidget(self.orb)
        top_bar.addWidget(search_icon)
        top_bar.addWidget(self.input_edit, 1)
        top_bar.addWidget(self.spectrum)
        top_bar.addWidget(self.state_badge)
        top_bar.addWidget(self.mic_btn)
        top_bar.addWidget(self.aura_btn)
        top_bar.addWidget(self.captions_btn)
        top_bar.addWidget(self.control_btn)
        top_bar.addWidget(self.send_btn)
        root.addWidget(self.top_bar_host)
        outer.addWidget(self.card)

        # Detached floating bottom capsule (never resizes or shakes the top Search bar!)
        self.panel_win = _HudDrawerWindow(glow_margin=self._glow_margin, width=640)
        panel_root = self.panel_win.root

        self.live_subtitle = QLabel("")
        self.live_subtitle.setWordWrap(True)
        self.live_subtitle.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        self.live_subtitle.setStyleSheet("font-size: 13px; color: #f1f5f9; padding: 4px 6px; line-height: 1.4;")
        self.live_subtitle.setVisible(False)
        panel_root.addWidget(self.live_subtitle)

        # Apple Writing Tools quick bar (shown via Alt+W or Spotlight 'Writing Tools')
        self.writing_bar = QWidget()
        self.writing_bar.setVisible(False)
        wb_row = QHBoxLayout(self.writing_bar)
        wb_row.setContentsMargins(2, 2, 2, 2)
        wb_row.setSpacing(5)
        for w_mode, w_lbl in (
            ("proofread", "Proofread"),
            ("friendly", "Friendly"),
            ("professional", "Pro"),
            ("concise", "Concise"),
            ("summarize", "Summarize"),
            ("translate", "Translate"),
            ("compose", "Compose"),
        ):
            pill = QPushButton(w_lbl)
            pill.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            pill.setCursor(Qt.CursorShape.PointingHandCursor)
            pill.setFixedHeight(25)
            pill.setStyleSheet(
                "QPushButton { background-color: rgba(255,255,255,16); color: #e2e8f0; "
                "border: 1px solid rgba(255,255,255,34); border-radius: 9px; padding: 2px 9px; font-size: 11px; }"
                "QPushButton:hover { background-color: rgba(56,189,248,55); border-color: rgba(125,211,252,150); }"
            )
            pill.clicked.connect(
                lambda _c=False, m=w_mode: self._trigger_writing_mode(m)
            )
            wb_row.addWidget(pill)
        wb_row.addStretch(1)
        wb_close = QPushButton()
        wb_close.setIcon(make_icon("close", "#94a3b8", 12))
        wb_close.setIconSize(QSize(12, 12))
        wb_close.setFixedSize(22, 22)
        wb_close.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        wb_close.clicked.connect(self.close_writing_tools)
        wb_row.addWidget(wb_close)
        panel_root.addWidget(self.writing_bar)

        # Live Instant Spotlight Suggestions Drawer (dynamically fits 1..6 rows in detached bottom capsule!)
        self.spotlight_drawer = QWidget()
        self.spotlight_drawer.setFixedHeight(0)
        self.spotlight_drawer.setVisible(False)
        self.spotlight_layout = QVBoxLayout(self.spotlight_drawer)
        self.spotlight_layout.setContentsMargins(0, 0, 0, 0)
        self.spotlight_layout.setSpacing(3)
        self.spotlight_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        panel_root.addWidget(self.spotlight_drawer)

        # Smooth Circular Countdown Timers Card
        self.timers_widget = LiveTimersWidget(
            get_timers_fn=self._get_timers_fn,
            on_toggle_pause=self._on_timer_pause,
            on_cancel=self._on_timer_cancel,
        )
        panel_root.addWidget(self.timers_widget)

        # Dynamic Rich Cards Drawer (Clock / Currency / Math / Info / Sources / Images / Weather / Telemetry)
        self.cards_container = QWidget()
        self.cards_container.setVisible(False)
        cards_outer = QVBoxLayout(self.cards_container)
        cards_outer.setContentsMargins(0, 2, 0, 0)
        cards_outer.setSpacing(6)

        cards_hdr = QHBoxLayout()
        cards_title = QLabel("RESULTS")
        cards_title.setStyleSheet("font-size: 10px; font-weight: 700; letter-spacing: 1px; color: #64748b;")
        clear_cards_btn = QPushButton()
        clear_cards_btn.setIcon(make_icon("close", "#94a3b8", 12))
        clear_cards_btn.setIconSize(QSize(12, 12))
        clear_cards_btn.setFixedSize(22, 22)
        clear_cards_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        clear_cards_btn.setToolTip("Clear results (Esc)")
        clear_cards_btn.clicked.connect(self.clear_rich_cards)
        cards_hdr.addWidget(cards_title)
        cards_hdr.addStretch(1)
        cards_hdr.addWidget(clear_cards_btn)
        cards_outer.addLayout(cards_hdr)

        self.cards_scroll = QScrollArea()
        self.cards_scroll.setWidgetResizable(True)
        self.cards_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.cards_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.cards_host = QWidget()
        self.cards_host.setStyleSheet("background: transparent;")
        self.cards_layout = QVBoxLayout(self.cards_host)
        self.cards_layout.setContentsMargins(0, 0, 2, 0)
        self.cards_layout.setSpacing(6)
        self.cards_scroll.setWidget(self.cards_host)
        cards_outer.addWidget(self.cards_scroll)
        panel_root.addWidget(self.cards_container)

        # Auto-opening Chat Conversation Drawer (opens when submitting a query)
        self.chat_drawer = QWidget()
        self.chat_drawer.setVisible(False)
        chat_outer = QVBoxLayout(self.chat_drawer)
        chat_outer.setContentsMargins(0, 2, 0, 0)
        chat_outer.setSpacing(5)

        chat_hdr = QHBoxLayout()
        chat_lbl = QLabel("CONVERSATION")
        chat_lbl.setStyleSheet("font-size: 10px; font-weight: 700; letter-spacing: 1px; color: #64748b;")
        close_chat_btn = QPushButton()
        close_chat_btn.setIcon(make_icon("close", "#94a3b8", 12))
        close_chat_btn.setIconSize(QSize(12, 12))
        close_chat_btn.setFixedSize(22, 22)
        close_chat_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        close_chat_btn.setToolTip("Close conversation (Esc)")
        close_chat_btn.clicked.connect(self.close_chat_drawer)
        chat_hdr.addWidget(chat_lbl)
        chat_hdr.addStretch(1)
        chat_hdr.addWidget(close_chat_btn)
        chat_outer.addLayout(chat_hdr)

        self.chat_scroll = QScrollArea()
        self.chat_scroll.setWidgetResizable(True)
        self.chat_scroll.setFixedHeight(205)
        self.chat_host = QWidget()
        self.chat_host.setStyleSheet("background: transparent;")
        self.chat_layout = QVBoxLayout(self.chat_host)
        self.chat_layout.setContentsMargins(2, 2, 2, 2)
        self.chat_layout.setSpacing(5)
        self.chat_layout.addStretch(1)
        self.chat_scroll.setWidget(self.chat_host)
        chat_outer.addWidget(self.chat_scroll)
        panel_root.addWidget(self.chat_drawer)

        # Micro Spotlight keyboard hint footer (visible when bottom panel open)
        self.footer_bar = QLabel("↑↓ Navigate   •   ↵ Select or Send   •   Esc Back or Sleep")
        self.footer_bar.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.footer_bar.setStyleSheet("font-size: 10px; color: #64748b; padding: 2px 2px 0 2px;")
        self.footer_bar.setVisible(False)
        panel_root.addWidget(self.footer_bar)

    def _setup_tray(self) -> None:
        self.tray = QSystemTrayIcon(_build_tray_icon(), self)
        self.tray.setToolTip(f"{self.config.assistant_name} — Hey Navox / Alt+Space")
        menu = QMenu()

        wake_act = QAction(f"Wake (Hey {self.config.assistant_name})", self)
        wake_act.triggered.connect(self.wake_requested.emit)
        sleep_act = QAction("Sleep (Hide)", self)
        sleep_act.triggered.connect(self.sleep_requested.emit)
        ctrl_act = QAction(f"Open {self.config.assistant_name} Control", self)
        ctrl_act.triggered.connect(self._launch_control_center)
        focus_act = QAction("Focus & Smart Calendar", self)
        focus_act.triggered.connect(lambda: self._launch_control_center(focus=True))
        vocab_act = QAction("IELTS Vocab Test Now", self)
        vocab_act.triggered.connect(lambda: self.spotlight_action_requested.emit("trigger_vocab_gate", ""))
        pomodoro_act = QAction("🍅 Pomodoro Timer", self)
        pomodoro_act.triggered.connect(self.toggle_pomodoro_requested.emit)
        self.aura_tray_act = QAction("Screen Edge Aura", self)
        self.aura_tray_act.setCheckable(True)
        self.aura_tray_act.setChecked(self._aura_enabled)
        self.aura_tray_act.triggered.connect(self.toggle_aura_requested.emit)
        quit_act = QAction("Power OFF", self)
        quit_act.triggered.connect(self.power_off_requested.emit)

        menu.addAction(wake_act)
        menu.addAction(sleep_act)
        menu.addAction(focus_act)
        menu.addAction(vocab_act)
        menu.addAction(pomodoro_act)
        menu.addAction(self.aura_tray_act)
        menu.addAction(ctrl_act)
        menu.addSeparator()
        menu.addAction(quit_act)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()
        self.set_aura_visual(self._aura_enabled)

    def _launch_control_center(self, focus: bool = False) -> None:
        if self._on_open_control and not focus:
            self._on_open_control()
            return
        args = ["--focus"] if focus else ["--control"]
        run_sh = PROJECT_ROOT / "run.sh"
        if run_sh.exists():
            subprocess.Popen([str(run_sh), *args], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            subprocess.Popen([sys.executable, "-m", "navox.main", *args], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def ensure_tray_visible(self) -> None:
        if self.tray and QSystemTrayIcon.isSystemTrayAvailable() and not self.tray.isVisible():
            self.tray.show()

    def _connect_signals(self) -> None:
        self.state_signal.connect(self._on_state)
        self.transcript_signal.connect(self._on_transcript)
        self.tool_signal.connect(self._on_tool_status)
        self.rich_card_signal.connect(self._on_rich_card)
        self.timers_changed_signal.connect(self._on_timers_changed)
        self.error_signal.connect(self._on_error)
        self.mic_level_signal.connect(self._on_mic_level)
        self.out_level_signal.connect(self._on_out_level)
        self.spectrum_signal.connect(self._on_spectrum)
        self.live_vision_signal.connect(self._on_live_vision)
        self.mic_device_signal.connect(self._on_mic_device_changed)
        self.clear_cards_signal.connect(self.clear_rich_cards)
        self.clear_chat_signal.connect(self.clear_chat)
        self.captions_control_signal.connect(self.set_captions_mode)
        self.confirm_request_signal.connect(self._on_confirm_request)

    def screen_geometry(self) -> QRect:
        if is_wayland_session() and not self._screen_geo.isEmpty():
            return QRect(self._screen_geo)
        return self.geometry()

    def _default_hud_origin(self) -> tuple[int, int] | None:
        """Compute top-center HUD position cleanly below any desktop top panel."""
        screen = QApplication.primaryScreen()
        if not screen:
            return None
        geo = screen.availableGeometry()
        full_geo = screen.geometry()
        x = geo.left() + max(0, (geo.width() - self.width()) // 2)
        y = max(geo.top() + 16, full_geo.top() + 46)
        return x, y

    def _anchor_panel(self) -> None:
        """Position and show/hide the detached bottom capsule below the fixed top search bar."""
        # Cards sizing must happen before panel geometry is computed
        if self.cards_layout.count() == 0:
            self.cards_container.setVisible(False)
            self.cards_host.setMinimumHeight(0)
            self.cards_scroll.setFixedHeight(0)
        else:
            avail_w = max(500, self.panel_win.width() - 28)
            self.cards_host.setFixedWidth(avail_w)
            self.cards_layout.invalidate()
            self.cards_layout.activate()
            total_h = 0
            for idx in range(self.cards_layout.count()):
                it = self.cards_layout.itemAt(idx)
                cw = it.widget() if it else None
                if cw is not None:
                    cw.setMaximumWidth(avail_w)
                    if cw.layout():
                        cw.layout().invalidate()
                        cw.layout().activate()
                    cw.adjustSize()
                    total_h += max(cw.minimumSizeHint().height(), cw.sizeHint().height(), cw.height())
            if self.cards_layout.count() > 1:
                total_h += self.cards_layout.spacing() * (self.cards_layout.count() - 1)
            self.cards_host.adjustSize()
            host_h = max(total_h + 4, self.cards_host.sizeHint().height() + 4)
            self.cards_host.setMinimumHeight(host_h)
            self.cards_scroll.setFixedHeight(min(380, host_h))
            self.cards_scroll.verticalScrollBar().setValue(0)
            self.cards_container.setVisible(True)
        self.cards_scroll.updateGeometry()

        has_content = bool(
            self._captions_on
            or not self.writing_bar.isHidden()
            or self._spotlight_items
            or self._has_active_timers
            or self.cards_layout.count() > 0
            or self._chat_open
        )
        self.footer_bar.setVisible(
            bool(
                (not self.writing_bar.isHidden())
                or self._spotlight_items
                or self.cards_layout.count() > 0
                or self._chat_open
            )
        )

        origin = self._default_hud_origin()
        if origin is None:
            return
        def_x, def_y = origin
        top_x = self._screen_geo.x() if self._screen_geo.width() > 0 else def_x
        top_y = self._screen_geo.y() if self._screen_geo.height() > 0 else def_y
        panel_x = top_x
        panel_y = top_y + self.height() - 8
        self.panel_win.sync_geometry(panel_x, panel_y, has_content)

    def _anchor_top_center(self) -> None:
        """Fix top bar at compact height; then delegate panel to _anchor_panel()."""
        # Top capsule height is ALWAYS compact — only top_bar_host (44px) + card margins (9+9px) + glow margins (12+12px)
        compact_h = max(78, self.top_bar_host.sizeHint().height() + 18 + self._glow_margin * 2)
        size_changed = (
            compact_h != self.height()
            or self.minimumHeight() != compact_h
            or self.maximumHeight() != compact_h
        )
        if size_changed:
            self.setFixedSize(self.width(), compact_h)
            self.resize(self.width(), compact_h)
        origin = self._default_hud_origin()
        if origin is None:
            self._anchor_panel()
            return
        x, y = origin
        prev_geo = self._screen_geo
        self._screen_geo = QRect(x, y, self.width(), compact_h)
        if is_wayland_session():
            if not self._ls_ready:
                self._ls_ready = configure_layer_window(
                    self,
                    layer=LAYER_OVERLAY,
                    anchors=ANCHOR_TOP | ANCHOR_LEFT,
                    margins=(x, y, 0, 0),
                    keyboard=KB_ON_DEMAND,
                    exclusive_zone=-1,
                    scope="navox-hud",
                )
            elif size_changed or prev_geo.x() != x or prev_geo.y() != y:
                move_layer_window(self, x, y, 0, 0)
        elif prev_geo.x() != x or prev_geo.y() != y:
            self.move(x, y)
        self._anchor_panel()

    _anchor_top_right = _anchor_top_center

    def _set_child_animations(self, active: bool) -> None:
        self.orb.set_animating(active)
        self.spectrum.set_animating(active)
        self.timers_widget.set_animating(active)

    def _sync_glass_blur(self, enabled: bool) -> None:
        if not is_wayland_session():
            return
        if not enabled:
            set_layer_blur(self, False)
            return
        rect = (
            self._glow_margin,
            self._glow_margin,
            max(20, self.width() - 2 * self._glow_margin),
            max(20, self.height() - 2 * self._glow_margin),
        )
        set_layer_blur(self, True, rect=rect, radius=24)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._glow_timer.isActive():
            self._glow_timer.start()
        self._set_child_animations(True)
        self._anchor_top_right()
        if is_wayland_session():
            move_layer_window(self, self._screen_geo.x(), self._screen_geo.y(), 0, 0)
            self._sync_glass_blur(self._open_snap is None and not self._closing_anim)

    def _stop_open_anim(self) -> None:
        self._closing_anim = False
        if self._open_anim is not None:
            self._open_anim.stop()
            self._open_anim = None
        if self._pos_anim is not None:
            self._pos_anim.stop()
            self._pos_anim = None
        if self._fade_anim is not None:
            self._fade_anim.stop()
            self._fade_anim = None
        self._open_progress = 1.0
        self._open_snap = None
        if self.card.graphicsEffect() is not None:
            self.card.setGraphicsEffect(None)

    def hideEvent(self, event) -> None:
        self._stop_open_anim()
        self._glow_timer.stop()
        self._set_child_animations(False)
        self.panel_win.hide()
        super().hideEvent(event)

    def closeEvent(self, event) -> None:
        self._stop_open_anim()
        self._glow_timer.stop()
        self._set_child_animations(False)
        self.panel_win.close()
        super().closeEvent(event)

    def _tick_edge_glow(self) -> None:
        self._edge_amp += (self._edge_target_amp - self._edge_amp) * 0.24
        self._edge_target_amp *= 0.89
        if self._current_state in {"speaking", "listening"}:
            speed = 2.6 + self._edge_amp * 5.2
        elif self._current_state in {"thinking", "connecting"}:
            speed = 2.0
        else:
            speed = 0.6
        self._edge_phase = (self._edge_phase + speed) % 360.0
        self.state_badge.step_spinner()
        self.update()

    def paintEvent(self, event) -> None:
        del event
        card_rect = QRectF(self.card.geometry())
        if card_rect.width() < 20 or card_rect.height() < 20:
            return

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        r = 24.0

        t_raw = self._open_progress
        t_clamped = max(0.0, min(1.0, t_raw))
        opening = self._open_snap is not None and (t_raw < 0.999 or (self._open_anim is not None and self._open_anim.state() == QVariantAnimation.State.Running))
        if opening:
            sx = max(0.82, 0.84 + 0.16 * t_raw)
            sy = max(0.68, 0.70 + 0.30 * t_raw)
            pivot = QPointF(card_rect.center().x(), card_rect.top() + card_rect.height() * 0.35)
            p.save()
            p.setOpacity(t_clamped)
            p.translate(pivot)
            p.scale(sx, sy)
            p.translate(-pivot)

        c1, c2, c3 = _STATE_PALETTES.get(self._current_state, _STATE_PALETTES["standby"])
        amp = max(0.0, min(1.0, self._edge_amp))
        glow = 0.68 if self._current_state in {"speaking", "listening", "thinking"} else 0.35

        rim_grad = QConicalGradient(card_rect.center(), self._edge_phase)
        for pos, col in ((0.0, c1), (0.34, c2), (0.68, c3), (1.0, c1)):
            c = QColor(col)
            c.setAlpha(int(95 + 115 * min(1.0, glow + amp * 0.3)))
            rim_grad.setColorAt(pos, c)
        card_path = _paint_glass_capsule(p, card_rect, r, QPen(rim_grad, 1.35))

        if opening:
            if self._open_snap is not None:
                p.save()
                p.setClipPath(card_path)
                p.drawPixmap(card_rect, self._open_snap, QRectF(self._open_snap.rect()))
                p.restore()
            p.restore()
        p.end()

    def mark_user_activity(self, focus_grace_sec: float = 0.0) -> None:
        """Record active keyboard/mouse interaction inside HUD or its detached drawer."""
        now = time.monotonic()
        self._last_ui_activity_at = now
        self._focus_loss_timer.stop()
        if focus_grace_sec > 0.0:
            self._focus_grace_until = max(self._focus_grace_until, now + focus_grace_sec)
        self.user_activity_signal.emit()

    def can_idle_sleep(self, now: float | None = None) -> bool:
        """Keep Navox awake while typing a prompt, reading cards/chat, hovering, or running tasks."""
        if (
            self._sleeping
            or self._modal_open
            or self._tool_running
            or self._live_vision_on
            or (self._has_active_timers and self._auto_wake_on_timers)
        ):
            return False
        if self._current_state in {"connecting", "thinking", "speaking"}:
            return False
        if self.input_edit.text().strip():
            return False
        t_now = time.monotonic() if now is None else now
        if (t_now - self._last_ui_activity_at) < 25.0:
            return False
        if self.underMouse() or self.panel_win.underMouse():
            return False
        has_panels = bool(
            self._chat_open
            or (not self.writing_bar.isHidden())
            or (not self.spotlight_drawer.isHidden())
            or self.cards_layout.count() > 0
            or self._captions_on
            or self.panel_win.isVisible()
        )
        if has_panels:
            # Never cut off open cards/chat/Spotlight on a short 15s mic idle; only auto-close if truly abandoned
            deep_idle_s = max(120, int(getattr(self.config, "idle_sleep_seconds", 45)) * 6)
            if self.isActiveWindow() or (t_now - self._last_ui_activity_at) < deep_idle_s:
                return False
        return True

    def should_hide_on_focus_loss(self) -> bool:
        """Keep Navox open when Chat/Writing/Results/Spotlight/Timers/Live/Working are active or an app was just launched."""
        if self._sleeping or self._modal_open or self._tool_running:
            return False
        if (
            self._chat_open
            or (not self.writing_bar.isHidden())
            or (self._has_active_timers and self._auto_wake_on_timers)
            or self._live_vision_on
        ):
            return False
        has_other_panel = bool(
            (not self.spotlight_drawer.isHidden())
            or self.cards_layout.count() > 0
            or (not self.writing_bar.isHidden())
            or self._chat_open
        )
        if has_other_panel or (self._auto_wake_on_timers and self.panel_win.isVisible()):
            return False
        if self.input_edit.text().strip():
            return False
        if self._current_state in {"connecting", "thinking", "speaking"}:
            return False
        if time.monotonic() < self._focus_grace_until:
            return False
        return True

    def _check_focus_loss_sleep(self) -> None:
        if (
            self._was_activated
            and not self.isActiveWindow()
            and not self.panel_win.isActiveWindow()
            and not self.underMouse()
            and not self.panel_win.underMouse()
            and self.should_hide_on_focus_loss()
        ):
            self._was_activated = False
            self.sleep_requested.emit()

    def _reset_input_and_drawers(self) -> None:
        """Reset prompt mode/placeholder and close transient input drawers."""
        self._compose_mode = False
        self._chat_open = False
        self.input_edit.clear()
        self.input_edit.setPlaceholderText(_DEFAULT_PLACEHOLDER)
        self.writing_bar.setVisible(False)
        self.chat_drawer.setVisible(False)
        self._clear_spotlight_drawer()

    def _handle_escape(self) -> None:
        self.mark_user_activity(focus_grace_sec=1.5)
        has_open_panels = bool(
            self.input_edit.text().strip()
            or (not self.writing_bar.isHidden())
            or (not self.spotlight_drawer.isHidden())
            or self._chat_open
            or (not self.cards_container.isHidden())
        )
        if has_open_panels:
            self._reset_input_and_drawers()
            self.clear_rich_cards()
            self._anchor_top_center()
            self.input_edit.setFocus()
            return
        self.sleep_requested.emit()

    def keyPressEvent(self, event) -> None:
        self.mark_user_activity(focus_grace_sec=1.0)
        if event.key() == Qt.Key.Key_Escape:
            self._handle_escape()
            event.accept()
            return
        super().keyPressEvent(event)

    def eventFilter(self, watched, event) -> bool:
        if watched is getattr(self, "panel_win", None):
            if event.type() in (QEvent.Type.MouseButtonPress, QEvent.Type.Wheel, QEvent.Type.Enter):
                self.mark_user_activity(focus_grace_sec=1.5)
            return super().eventFilter(watched, event)
        if watched is self.input_edit and event.type() == QEvent.Type.KeyPress:
            self.mark_user_activity(focus_grace_sec=1.5)
            key = event.key()
            if key == Qt.Key.Key_Escape:
                self._handle_escape()
                return True
            if key == Qt.Key.Key_Down and self._spotlight_buttons:
                self._set_spotlight_selection((self._spotlight_selected_idx + 1) % len(self._spotlight_buttons))
                return True
            if key == Qt.Key.Key_Up and self._spotlight_buttons:
                self._set_spotlight_selection((self._spotlight_selected_idx - 1) % len(self._spotlight_buttons))
                return True
        return super().eventFilter(watched, event)

    def changeEvent(self, event) -> None:
        if event.type() == QEvent.Type.ActivationChange:
            if self.isActiveWindow():
                self._was_activated = True
                self._focus_loss_timer.stop()
            elif self._was_activated and self.should_hide_on_focus_loss():
                # Debounce transient Wayland activation flickers (hover/button/layer updates)
                self._focus_loss_timer.start()
        super().changeEvent(event)

    def mousePressEvent(self, event) -> None:
        self.mark_user_activity(focus_grace_sec=1.5)
        if event.button() == Qt.MouseButton.LeftButton:
            if is_wayland_session():
                self._drag_pos = event.position().toPoint()
            else:
                self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            if is_wayland_session():
                delta = event.position().toPoint() - self._drag_pos
                nx = max(0, self._screen_geo.x() + delta.x())
                ny = max(0, self._screen_geo.y() + delta.y())
                self._screen_geo.moveTo(nx, ny)
                move_layer_window(self, nx, ny, 0, 0)
                if self.panel_win.isVisible():
                    self.panel_win.sync_position(nx, ny + self.height() - 8)
            else:
                new_pos = event.globalPosition().toPoint() - self._drag_pos
                self.move(new_pos)
                if self.panel_win.isVisible():
                    self.panel_win.sync_position(new_pos.x(), new_pos.y() + self.height() - 8)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._drag_pos = None
        super().mouseReleaseEvent(event)

    @Slot(bool)
    def set_sleep_mode(self, sleeping: bool, animate: bool = True) -> None:
        if sleeping:
            if animate and self._sleeping and self._closing_anim:
                return
            self._sleeping = True
            self._stop_open_anim()
            self._was_activated = False
            if self._has_active_timers:
                self._reset_input_and_drawers()
                self.cards_container.setVisible(False)
                self._anchor_top_center()
                self.show()
                return
            if animate and self.isVisible() and os.environ.get("QT_QPA_PLATFORM") != "offscreen":
                self._closing_anim = True
                self._sync_glass_blur(False)
                if self.panel_win.isVisible():
                    self.panel_win.fade_hide()
                self._open_snap = self.card.grab()
                op_fx = QGraphicsOpacityEffect(self.card)
                op_fx.setOpacity(0.0)
                self.card.setGraphicsEffect(op_fx)
                self._open_progress = 1.0
                self._reset_input_and_drawers()
                self.cards_container.setVisible(False)

                start_pos = QPoint(self._screen_geo.x(), self._screen_geo.y()) if is_wayland_session() else self.pos()
                end_pos = QPoint(start_pos.x(), max(0, start_pos.y() - 14))

                if is_wayland_session():
                    pos_anim = QVariantAnimation(self)
                    pos_anim.setDuration(210)
                    pos_anim.setStartValue(start_pos.y())
                    pos_anim.setEndValue(end_pos.y())
                    pos_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
                    pos_anim.valueChanged.connect(lambda vy, px=start_pos.x(): move_layer_window(self, px, int(vy), 0, 0))
                    pos_anim.start()
                    op_anim = None
                else:
                    pos_anim = QPropertyAnimation(self, b"pos", self)
                    pos_anim.setDuration(210)
                    pos_anim.setStartValue(start_pos)
                    pos_anim.setEndValue(end_pos)
                    pos_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
                    pos_anim.start()
                    op_anim = QPropertyAnimation(self, b"windowOpacity", self)
                    op_anim.setDuration(200)
                    op_anim.setStartValue(self.windowOpacity())
                    op_anim.setEndValue(0.0)
                    op_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
                    op_anim.start()

                vanish = QVariantAnimation(self)
                vanish.setDuration(210)
                vanish.setStartValue(1.0)
                vanish.setEndValue(0.0)
                vanish.setEasingCurve(QEasingCurve.Type.OutCubic)

                def _tick_out(val) -> None:
                    self._open_progress = float(val)
                    self.update()

                def _done_out() -> None:
                    self._closing_anim = False
                    self._open_progress = 1.0
                    self._open_snap = None
                    if self.card.graphicsEffect() is not None:
                        self.card.setGraphicsEffect(None)
                    if self._sleeping:
                        self.hide()
                        # Restore resting coordinate while hidden so next wake aligns cleanly
                        if is_wayland_session():
                            move_layer_window(self, start_pos.x(), start_pos.y(), 0, 0)
                        else:
                            self.move(start_pos)
                            self.setWindowOpacity(1.0)

                vanish.valueChanged.connect(_tick_out)
                vanish.finished.connect(_done_out)
                self._fade_anim = op_anim
                self._pos_anim = pos_anim
                self._open_anim = vanish
                vanish.start()
                return
            self._reset_input_and_drawers()
            self.cards_container.setVisible(False)
            self.panel_win.hide()
            self.hide()
            return

        self._sleeping = False
        self._focus_loss_timer.stop()
        self._last_ui_activity_at = time.monotonic()
        self.panel_win._stop_fade_anim()

        self._stop_open_anim()
        self._anchor_top_center()
        QTimer.singleShot(40, self.input_edit.setFocus)
        if animate:
            end_pos = QPoint(self._screen_geo.x(), self._screen_geo.y()) if is_wayland_session() else self.pos()
            start_pos = QPoint(end_pos.x(), max(0, end_pos.y() - 18))
            self._open_snap = self.card.grab()
            op_fx = QGraphicsOpacityEffect(self.card)
            op_fx.setOpacity(0.0)
            self.card.setGraphicsEffect(op_fx)
            self._open_progress = 0.0
            if not is_wayland_session():
                self.setWindowOpacity(0.0)
                self.move(start_pos)
            else:
                move_layer_window(self, start_pos.x(), start_pos.y(), 0, 0)
            self.show()
            if is_wayland_session():
                move_layer_window(self, start_pos.x(), start_pos.y(), 0, 0)
            self.raise_()
            self.activateWindow()

            if is_wayland_session():
                pos_anim = QVariantAnimation(self)
                pos_anim.setDuration(220)
                pos_anim.setStartValue(start_pos.y())
                pos_anim.setEndValue(end_pos.y())
                pos_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
                pos_anim.valueChanged.connect(lambda vy, px=end_pos.x(): move_layer_window(self, px, int(vy), 0, 0))
                pos_anim.start()
                op_anim = QVariantAnimation(self)
                op_anim.setDuration(190)
                op_anim.setStartValue(0.0)
                op_anim.setEndValue(1.0)
                op_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
                op_anim.start()
            else:
                pos_anim = QPropertyAnimation(self, b"pos", self)
                pos_anim.setDuration(240)
                pos_anim.setStartValue(start_pos)
                pos_anim.setEndValue(end_pos)
                pos_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
                pos_anim.start()
                op_anim = QPropertyAnimation(self, b"windowOpacity", self)
                op_anim.setDuration(190)
                op_anim.setStartValue(0.0)
                op_anim.setEndValue(1.0)
                op_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
                op_anim.start()

            bloom = QVariantAnimation(self)
            bloom.setDuration(240)
            bloom.setStartValue(0.0)
            bloom.setEndValue(1.0)
            bloom.setEasingCurve(QEasingCurve.Type.OutBack)

            def _on_tick(val) -> None:
                self._open_progress = float(val)
                self.update()

            def _on_done() -> None:
                self._open_progress = 1.0
                self._open_snap = None
                if self.card.graphicsEffect() is not None:
                    self.card.setGraphicsEffect(None)
                if not self._sleeping:
                    self._sync_glass_blur(True)
                self.update()

            bloom.valueChanged.connect(_on_tick)
            bloom.finished.connect(_on_done)
            self._fade_anim = op_anim
            self._pos_anim = pos_anim
            self._open_anim = bloom
            bloom.start()
        else:
            if not is_wayland_session():
                self.setWindowOpacity(1.0)
            self.show()
            if is_wayland_session():
                move_layer_window(self, self._screen_geo.x(), self._screen_geo.y(), 0, 0)
            self.raise_()
            self.activateWindow()

    @Slot(list)
    def _on_timers_changed(self, timers: list) -> None:
        self._has_active_timers = bool(timers)
        self.timers_widget.refresh()
        if self._has_active_timers:
            if self._auto_wake_on_timers:
                if not self.isVisible():
                    self.set_sleep_mode(False, animate=True)
                else:
                    self._anchor_top_right()
            elif self.isVisible():
                self._anchor_top_center()
        elif self._sleeping:
            self.hide()
        else:
            self._anchor_top_right()

    @Slot()
    def toggle_captions(self) -> None:
        self.set_captions_mode("toggle")

    @Slot(str)
    def set_captions_mode(self, action: str = "toggle") -> None:
        act = (action or "toggle").strip().lower()
        if act in {"status", "get"}:
            return
        if act in {"on", "enable", "true"}:
            target = True
        elif act in {"off", "disable", "false"}:
            target = False
        else:
            target = not self._captions_on
        if target == self._captions_on and act != "toggle":
            return
        self._captions_on = target
        self.live_subtitle.setVisible(self._captions_on)
        if self._captions_on:
            self.captions_btn.setIcon(make_icon("captions", "#bae6fd", 15))
            self.captions_btn.setStyleSheet(
                "QPushButton { background-color: rgba(56, 189, 248, 52); "
                "border: 1px solid rgba(125, 211, 252, 130); border-radius: 9px; }"
            )
        else:
            self.captions_btn.setIcon(make_icon("captions", "#94a3b8", 15))
            self.captions_btn.setStyleSheet("")
        self._anchor_top_center()

    @Slot()
    def open_writing_tools(self) -> None:
        self.mark_user_activity(focus_grace_sec=1.5)
        if self._sleeping:
            self.wake_requested.emit()
        self.writing_bar.setVisible(True)
        self._anchor_top_center()

    @Slot()
    def close_writing_tools(self) -> None:
        self.mark_user_activity(focus_grace_sec=1.5)
        self._compose_mode = False
        if not self._chat_open:
            self.input_edit.setPlaceholderText(_DEFAULT_PLACEHOLDER)
        self.writing_bar.setVisible(False)
        self._anchor_top_center()

    @Slot()
    def open_compose_prompt(self, initial_prompt: str = "") -> None:
        self.mark_user_activity(focus_grace_sec=2.0)
        if self._sleeping:
            self.wake_requested.emit()
        self._compose_mode = True
        self.writing_bar.setVisible(True)
        self.input_edit.setPlaceholderText("Compose: nima yozishni xohlaysiz? (Enter — yaratish)")
        self.input_edit.setText(initial_prompt)
        self.input_edit.setCursorPosition(len(self.input_edit.text()))
        self.input_edit.setFocus()
        self._anchor_top_center()

    def _trigger_writing_mode(self, mode: str) -> None:
        txt = self.input_edit.text().strip()
        if mode == "compose" and not txt:
            self.open_compose_prompt()
            return
        self.input_edit.clear()
        self._clear_spotlight_drawer()
        self.spotlight_action_requested.emit("writing_tool", f"{mode}::{txt}")

    @Slot()
    def open_chat_drawer(self) -> None:
        self.mark_user_activity(focus_grace_sec=1.5)
        if self._sleeping:
            self.wake_requested.emit()
        self._chat_open = True
        self._clear_spotlight_drawer()
        self.input_edit.setPlaceholderText("Message Navox...")
        self.chat_drawer.setVisible(True)
        self.input_edit.setFocus()
        self._anchor_top_center()

    @Slot()
    def close_chat_drawer(self) -> None:
        self.mark_user_activity(focus_grace_sec=1.5)
        self._chat_open = False
        self.chat_drawer.setVisible(False)
        if not self._compose_mode:
            self.input_edit.setPlaceholderText(_DEFAULT_PLACEHOLDER)
        self._anchor_top_center()

    @Slot()
    def toggle_chat_drawer(self) -> None:
        if self._chat_open:
            self.close_chat_drawer()
        else:
            self.open_chat_drawer()

    def _purge_spotlight_rows(self) -> None:
        self._spotlight_items = []
        self._spotlight_buttons = []
        self._spotlight_selected_idx = 0
        while self.spotlight_layout.count():
            item = self.spotlight_layout.takeAt(0)
            w = item.widget() if item else None
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

    def _clear_spotlight_drawer(self) -> None:
        self._purge_spotlight_rows()
        self.spotlight_drawer.setFixedHeight(0)
        self.spotlight_drawer.setVisible(False)

    def _set_spotlight_selection(self, idx: int) -> None:
        if not self._spotlight_buttons:
            return
        self._spotlight_selected_idx = max(0, min(idx, len(self._spotlight_buttons) - 1))
        for i, row in enumerate(self._spotlight_buttons):
            row.set_selected(i == self._spotlight_selected_idx)

    @Slot(str)
    def _on_spotlight_query_changed(self, text: str) -> None:
        self.mark_user_activity(focus_grace_sec=1.5)
        if self._compose_mode or self._chat_open:
            if not self.spotlight_drawer.isHidden():
                self._clear_spotlight_drawer()
                self._anchor_panel()
            return
        q = text.strip()
        if not q:
            self._clear_spotlight_drawer()
            self._anchor_panel()
            return
        items = self._spotlight.search(q, max_items=6)
        if not items:
            self._clear_spotlight_drawer()
            self._anchor_panel()
            return

        was_open = (not self.spotlight_drawer.isHidden()) and self.panel_win.isVisible()
        # Row height = 52px, gap = 3px
        new_panel_h = len(items) * 52 + max(0, len(items) - 1) * 3
        self.spotlight_drawer.setUpdatesEnabled(False)
        try:
            self._purge_spotlight_rows()
            self._spotlight_items = items
            for item in items:
                row = _SpotlightRow(item)
                row.activated.connect(self._activate_spotlight_item)
                self.spotlight_layout.addWidget(row)
                self._spotlight_buttons.append(row)
            self._set_spotlight_selection(0)
            self.spotlight_drawer.setFixedHeight(new_panel_h)
            if self.spotlight_drawer.isHidden():
                self.spotlight_drawer.setVisible(True)
        finally:
            self.spotlight_drawer.setUpdatesEnabled(True)

        if not was_open:
            self._anchor_top_center()
        else:
            # Only update panel geometry — top bar stays fixed
            self._anchor_panel()

    def _on_spotlight_enter(self) -> None:
        if self._compose_mode:
            prompt = self.input_edit.text().strip()
            self._compose_mode = False
            self.input_edit.setPlaceholderText(_DEFAULT_PLACEHOLDER)
            self.input_edit.clear()
            self._clear_spotlight_drawer()
            self._anchor_panel()
            if prompt:
                self.spotlight_action_requested.emit("writing_tool", f"compose::{prompt}")
            return
        if self._chat_open:
            self._on_submit_text()
            return
        if self._spotlight_items and 0 <= self._spotlight_selected_idx < len(self._spotlight_items):
            self._activate_spotlight_item(self._spotlight_items[self._spotlight_selected_idx])
            return
        self._on_submit_text()

    def _activate_spotlight_item(self, item: dict) -> None:
        atype = item.get("action_type", "")
        payload = str(item.get("action_payload") or "")
        if atype == "ask_ai":
            txt = payload or self.input_edit.text().strip()
            if txt:
                self._send_prompt_and_open_chat(txt)
            return
        if atype == "copy":
            from PySide6.QtGui import QGuiApplication

            cb = QGuiApplication.clipboard()
            if cb is not None and payload:
                cb.setText(payload)
            if item.get("hero_card"):
                self._on_rich_card({"type": "hero", "data": item["hero_card"]})
            elif payload:
                self._on_rich_card(
                    {
                        "type": "hero",
                        "data": {
                            "category": str(item.get("badge") or "RESULT").upper(),
                            "title": item.get("subtitle", ""),
                            "main_value": payload,
                            "subtitle": "Copied to clipboard",
                        },
                    }
                )
            self.input_edit.clear()
            self._clear_spotlight_drawer()
            self._anchor_panel()
            return
        self.input_edit.clear()
        self._clear_spotlight_drawer()
        self._anchor_panel()
        self.spotlight_action_requested.emit(atype, payload)

    def _send_prompt_and_open_chat(self, txt: str) -> None:
        self.mark_user_activity(focus_grace_sec=4.0)
        self.input_edit.clear()
        self._clear_spotlight_drawer()
        self.open_chat_drawer()
        self.send_text_requested.emit(txt)

    def _on_submit_text(self) -> None:
        txt = self.input_edit.text().strip()
        if not txt:
            return
        self._send_prompt_and_open_chat(txt)

    @Slot()
    def clear_rich_cards(self) -> None:
        self.mark_user_activity(focus_grace_sec=1.5)
        while self.cards_layout.count():
            item = self.cards_layout.takeAt(0)
            w = item.widget() if item else None
            if w is not None:
                self.cards_layout.removeWidget(w)
                w.hide()
                w.setParent(None)
                w.deleteLater()
        self.cards_container.setVisible(False)
        self.cards_host.adjustSize()
        self.cards_scroll.updateGeometry()
        self.cards_container.updateGeometry()
        self._anchor_top_center()
        QTimer.singleShot(25, self._anchor_top_center)

    @Slot()
    def clear_chat(self) -> None:
        self._partial_label = None
        self._partial_role = ""
        self.live_subtitle.clear()
        for idx in range(self.chat_layout.count() - 1, -1, -1):
            item = self.chat_layout.itemAt(idx)
            w = item.widget() if item else None
            if w is not None:
                self.chat_layout.takeAt(idx)
                w.hide()
                w.setParent(None)
                w.deleteLater()
        self.chat_host.adjustSize()
        self._anchor_top_center()

    def _on_tray_activated(self, reason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            if self._sleeping or not self.isVisible():
                self.wake_requested.emit()
            else:
                self.sleep_requested.emit()

    @Slot()
    def toggle_visibility(self) -> None:
        if self.isVisible():
            self.sleep_requested.emit()
        else:
            self.wake_requested.emit()

    def set_mic_visual(self, enabled: bool) -> None:
        self._mic_enabled = enabled
        self.mic_btn.setIcon(make_icon("mic" if enabled else "mic_off", "#7dd3fc" if enabled else "#fb7185", 14))

    def set_aura_visual(self, enabled: bool) -> None:
        self._aura_enabled = bool(enabled)
        if self._aura_enabled:
            self.aura_btn.setIcon(make_icon("sparkles", "#c084fc", 14))
            self.aura_btn.setStyleSheet(
                "QPushButton { background-color: rgba(168, 85, 247, 46); "
                "border: 1px solid rgba(192, 132, 252, 120); border-radius: 9px; }"
            )
            self.aura_btn.setToolTip("Screen Edge Aura: ON (click to disable)")
        else:
            self.aura_btn.setIcon(make_icon("sparkles", "#64748b", 14))
            self.aura_btn.setStyleSheet("")
            self.aura_btn.setToolTip("Screen Edge Aura: OFF (click to enable)")
        if hasattr(self, "aura_tray_act") and self.aura_tray_act is not None:
            self.aura_tray_act.setChecked(self._aura_enabled)

    @Slot(str)
    def _on_mic_device_changed(self, label: str) -> None:
        self.mic_btn.setToolTip(f"Mic: {label}")

    @Slot(bool)
    def _on_live_vision(self, enabled: bool) -> None:
        self._live_vision_on = enabled

    def _apply_state_badge_style(self, state: str, spinning: bool | None = None) -> None:
        palettes = {
            "listening": ("#bae6fd", "rgba(56, 189, 248, 36)", "rgba(56, 189, 248, 110)"),
            "speaking": ("#fbcfe8", "rgba(244, 114, 182, 36)", "rgba(244, 114, 182, 110)"),
            "thinking": ("#fde68a", "rgba(251, 191, 36, 36)", "rgba(251, 191, 36, 110)"),
            "connecting": ("#ddd6fe", "rgba(139, 92, 246, 36)", "rgba(139, 92, 246, 110)"),
            "error": ("#fecdd3", "rgba(244, 63, 94, 42)", "rgba(251, 113, 133, 120)"),
            "no_key": ("#fde68a", "rgba(245, 158, 11, 36)", "rgba(245, 158, 11, 110)"),
        }
        fg, bg, bd = palettes.get(state, ("#cbd5e1", "rgba(255, 255, 255, 16)", "rgba(255, 255, 255, 26)"))
        spin = (state in {"connecting", "thinking"}) if spinning is None else spinning
        pad = "1px 8px 1px 22px" if spin else "1px 8px"
        self.state_badge.set_spinner(spin, fg)
        self.state_badge.setStyleSheet(
            f"background-color: {bg}; color: {fg}; border: 1px solid {bd}; "
            f"border-radius: 10px; padding: {pad}; font-size: 10px; font-weight: 700;"
        )

    @Slot(str)
    def _on_state(self, state: str) -> None:
        self._current_state = state
        self.orb.set_state(state)
        self.spectrum.set_state(state)
        show_spec = state in {"listening", "speaking", "connecting", "thinking"}
        if self.spectrum.isVisible() != show_spec:
            self.spectrum.setVisible(show_spec)
        self.state_badge.setText(_STATE_LABELS.get(state, state))
        self._apply_state_badge_style(state)
        if state in {"standby", "sleep"}:
            self._edge_target_amp = 0.0
        else:
            self._edge_target_amp = max(self._edge_target_amp, 0.35)
        if state == "sleep":
            self.set_sleep_mode(True)
        elif self._sleeping:
            self.set_sleep_mode(False)
        self.update()

    @Slot(float)
    def _on_mic_level(self, level: float) -> None:
        if self._mic_enabled:
            self.orb.set_amplitude(level)
            self._edge_target_amp = max(self._edge_target_amp, min(1.0, float(level)))

    @Slot(float)
    def _on_out_level(self, level: float) -> None:
        if level > 0.005:
            self.orb.set_amplitude(level)
            self._edge_target_amp = max(self._edge_target_amp, min(1.0, float(level)))

    @Slot(str, list)
    def _on_spectrum(self, _source: str, bars: list) -> None:
        self.spectrum.set_spectrum(bars)

    @Slot(str, str)
    def _on_tool_status(self, tool_name: str, status: str) -> None:
        self._tool_running = status == "running"
        if tool_name in {"manage_app", "files_action", "open_application", "focus_window", "open_url", "open_path"}:
            self._focus_grace_until = time.monotonic() + 6.0
        elif status == "running" or tool_name == "writing_tool":
            self._focus_grace_until = time.monotonic() + 6.0
        # Keep HUD clean: subtly show Working... only inside the header pill, never hanging below!
        if status == "running":
            self.state_badge.setText("Working")
            self._apply_state_badge_style("thinking", spinning=True)
        else:
            self.state_badge.setText(_STATE_LABELS.get(self._current_state, "Ready"))
            self._apply_state_badge_style(self._current_state)

    @Slot(dict)
    def _on_rich_card(self, payload: dict) -> None:
        ctype = payload.get("type", "")
        widget: QWidget | None = None
        if ctype == "sources":
            widget = build_sources_card(payload.get("query", ""), payload.get("items", []))
        elif ctype == "images":
            widget = build_images_card(payload.get("query", ""), payload.get("items", []))
        elif ctype == "weather":
            widget = build_weather_card(payload.get("data", {}))
        elif ctype == "telemetry":
            widget = build_telemetry_card(payload.get("data", {}))
        elif ctype == "clock":
            widget = build_clock_card(payload.get("data", {}))
        elif ctype == "reminders":
            def _refresh_rems() -> None:
                if self._memory is not None:
                    self.rich_card_signal.emit(
                        {"type": "reminders", "reminders": self._memory.list_reminders(include_triggered=False)}
                    )

            def _rem_done(rid: int) -> None:
                if self._memory is not None:
                    self._memory.complete_reminder(reminder_id=rid)
                    _refresh_rems()

            def _rem_snooze(rid: int, sec: float) -> None:
                if self._memory is not None:
                    self._memory.snooze_reminder(reminder_id=rid, delay_seconds=sec)
                    _refresh_rems()

            def _rem_del(rid: int) -> None:
                if self._memory is not None:
                    self._memory.delete_reminder(reminder_id=rid)
                    _refresh_rems()

            widget = build_reminders_card(
                payload.get("reminders") or [],
                highlight_id=payload.get("highlight_id"),
                on_done=_rem_done if self._memory is not None else None,
                on_snooze=_rem_snooze if self._memory is not None else None,
                on_delete=_rem_del if self._memory is not None else None,
            )
        elif ctype == "hero":
            widget = build_spotlight_hero_card(payload.get("data", {}), on_replace=self.replace_text_requested.emit)

        if widget is None:
            return

        if self._sleeping:
            self.set_sleep_mode(False)

        # Clear any previous result card so fresh results never stack or clip behind old cards
        while self.cards_layout.count():
            old = self.cards_layout.takeAt(0)
            ow = old.widget() if old else None
            if ow is not None:
                self.cards_layout.removeWidget(ow)
                ow.hide()
                ow.setParent(None)
                ow.deleteLater()

        self.cards_layout.addWidget(widget)
        self.cards_container.setVisible(True)
        self._anchor_top_center()
        QTimer.singleShot(20, self._anchor_top_center)

    @Slot(str)
    def _on_error(self, msg: str) -> None:
        self.live_subtitle.setText(f"⚠ {msg}")
        self.state_badge.setToolTip(msg)
        if self._captions_on:
            self._anchor_top_right()
        self._append_bubble("system", f"⚠ {msg}")

    @Slot(str, str, bool)
    def _on_transcript(self, role: str, text: str, is_partial: bool) -> None:
        prefix = "You: " if role == "user" else f"{self.config.assistant_name}: "
        snippet = text[-125:] if len(text) > 125 else text
        self.live_subtitle.setText(f"{prefix}{snippet}")
        if self._captions_on:
            self._anchor_top_right()

        if is_partial:
            if self._partial_label is None or self._partial_role != role:
                self._partial_label = self._create_bubble(role, text)
                self._partial_role = role
            else:
                self._partial_label.setText(text)
        else:
            if self._partial_label is not None and self._partial_role == role:
                self._partial_label.setText(text)
                self._partial_label = None
                self._partial_role = ""
            else:
                self._append_bubble(role, text)
        self._scroll_chat_bottom()

    def _create_bubble(self, role: str, text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setWordWrap(True)
        lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        if role == "user":
            lbl.setStyleSheet(
                "background-color: rgba(79, 70, 229, 105); color: #f8fafc; "
                "border: 1px solid rgba(129, 140, 248, 120); border-radius: 12px; "
                "padding: 8px 12px; font-size: 13px; line-height: 1.4;"
            )
            lbl.setAlignment(Qt.AlignmentFlag.AlignRight)
        elif role == "system":
            lbl.setStyleSheet(
                "background-color: rgba(245, 158, 11, 48); color: #fef3c7; "
                "border: 1px solid rgba(245, 158, 11, 95); border-radius: 10px; "
                "padding: 7px 10px; font-size: 12.5px; line-height: 1.38;"
            )
        else:
            lbl.setStyleSheet(
                "background-color: rgba(20, 184, 166, 52); color: #f0fdfa; "
                "border: 1px solid rgba(45, 212, 191, 90); border-radius: 12px; "
                "padding: 8px 12px; font-size: 13px; line-height: 1.42;"
            )
        idx = max(0, self.chat_layout.count() - 1)
        self.chat_layout.insertWidget(idx, lbl)
        return lbl

    def _append_bubble(self, role: str, text: str) -> None:
        self._create_bubble(role, text)
        while self.chat_layout.count() > 40:
            item = self.chat_layout.takeAt(0)
            if item and item.widget():
                item.widget().deleteLater()
        self._scroll_chat_bottom()

    def _scroll_chat_bottom(self) -> None:
        bar = self.chat_scroll.verticalScrollBar()
        bar.setValue(bar.maximum())

    def ask_confirmation_blocking(self, title: str, body: str) -> bool:
        box = {"event": threading.Event(), "approved": False}
        self.confirm_request_signal.emit(title, body, box)
        box["event"].wait(timeout=60.0)
        return bool(box["approved"])

    @Slot(str, str, object)
    def _on_confirm_request(self, title: str, body: str, box: dict) -> None:
        self._modal_open = True
        try:
            if self._sleeping:
                self.set_sleep_mode(False)
            self.show()
            self.raise_()
            reply = QMessageBox.question(
                self,
                title,
                body,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            box["approved"] = reply == QMessageBox.StandardButton.Yes
        finally:
            self._modal_open = False
            box["event"].set()
