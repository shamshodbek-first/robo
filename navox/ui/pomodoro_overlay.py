"""Standalone Floating Pomodoro & Countdown HUD Widget (independent of Spotlight HUD)."""

from __future__ import annotations

import os
from typing import Any, Callable

from PySide6.QtCore import QPoint, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QColor, QLinearGradient, QMouseEvent, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from navox.core.native_bridge import (
    ANCHOR_RIGHT,
    ANCHOR_TOP,
    KB_NONE,
    LAYER_TOP,
    configure_layer_window,
    is_wayland_session,
)
from navox.ui.rich_cards import CircularTimerRing


_PRESETS: tuple[tuple[str, str, int, str], ...] = (
    ("focus", "🍅 25m", 25, "Pomodoro Focus"),
    ("deep", "⚡ 50m", 50, "Deep Work"),
    ("sprint", "📘 15m", 15, "Sprint"),
    ("break", "☕ 5m", 5, "Break"),
)


class _PomodoroGlassCard(QFrame):
    """Cached QPixmap frosted glass card with Pomodoro coral/emerald/amber glow border."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._mode_kind = "focus"  # focus | break | paused | done
        self._compact = True
        self._cache_pixmap: QPixmap | None = None
        self._cache_key: tuple[int, int, str, bool] | None = None
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

    def set_visual_mode(self, mode_kind: str, compact: bool) -> None:
        if mode_kind != self._mode_kind or compact != self._compact:
            self._mode_kind = mode_kind
            self._compact = compact
            self.update()

    def paintEvent(self, _event) -> None:
        w, h = self.width(), self.height()
        if w < 32 or h < 24:
            return
        key = (w, h, self._mode_kind, self._compact)
        if self._cache_pixmap is None or self._cache_key != key:
            pm = QPixmap(w, h)
            pm.fill(Qt.GlobalColor.transparent)
            p = QPainter(pm)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            radius = min(22.0, h / 2.0) if self._compact else 20.0
            rect = self.rect().adjusted(2, 2, -2, -2)

            bg = QLinearGradient(0, 0, w, h)
            if self._mode_kind == "break":
                bg.setColorAt(0.0, QColor(12, 34, 42, 232))
                bg.setColorAt(1.0, QColor(14, 24, 38, 236))
                b1, b2 = QColor(52, 211, 153, 210), QColor(56, 189, 248, 210)
            elif self._mode_kind == "paused":
                bg.setColorAt(0.0, QColor(34, 26, 22, 232))
                bg.setColorAt(1.0, QColor(24, 20, 34, 236))
                b1, b2 = QColor(251, 191, 36, 215), QColor(251, 146, 60, 210)
            elif self._mode_kind == "done":
                bg.setColorAt(0.0, QColor(16, 44, 36, 238))
                bg.setColorAt(1.0, QColor(20, 32, 54, 238))
                b1, b2 = QColor(52, 211, 153, 235), QColor(167, 243, 208, 220)
            else:
                # Warm Pomodoro Tomato-Coral + Obsidian Glass
                bg.setColorAt(0.0, QColor(34, 16, 28, 232))
                bg.setColorAt(0.55, QColor(22, 20, 42, 234))
                bg.setColorAt(1.0, QColor(16, 22, 42, 236))
                b1, b2 = QColor(251, 113, 133, 215), QColor(251, 146, 60, 210)

            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(bg)
            p.drawRoundedRect(rect, radius, radius)

            border = QLinearGradient(0, 0, w, h)
            border.setColorAt(0.0, b1)
            border.setColorAt(1.0, b2)
            p.setPen(QPen(border, 1.6))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(rect, radius, radius)
            p.end()
            self._cache_pixmap = pm
            self._cache_key = key

        painter = QPainter(self)
        painter.drawPixmap(0, 0, self._cache_pixmap)
        painter.end()


def _fmt_clock(seconds: float) -> str:
    sec = max(0, int(round(seconds)))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"


class PomodoroOverlay(QWidget):
    """Standalone floating Pomodoro & Countdown Timer Widget in the top-right corner."""

    start_timer_requested = Signal(float, str, bool)  # duration_sec, label, is_pomodoro_focus
    pause_timer_requested = Signal(int)
    adjust_timer_requested = Signal(int, float)
    cancel_timer_requested = Signal(int)
    closed = Signal()

    def __init__(
        self,
        get_timers_fn: Callable[[], list[dict[str, Any]]] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._get_timers_fn = get_timers_fn or (lambda: [])
        self._compact = True
        self._ls_ready = False
        self._selected_kind = "focus"
        self._selected_minutes = 25
        self._selected_label = "Pomodoro Focus"
        self._active_timer_id: int | None = None
        self._pomodoro_owned_ids: set[int] = set()
        self._completed_cycles = 0
        self._just_finished_label = ""
        self._drag_offset: QPoint | None = None
        self._user_hidden = False

        self.setWindowTitle("Navox Pomodoro Timer")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        self._ticker = QTimer(self)
        self._ticker.setInterval(250)
        self._ticker.timeout.connect(self.refresh)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.card = _PomodoroGlassCard()
        self.card.setObjectName("pomodoroCard")
        c_lay = QVBoxLayout(self.card)
        c_lay.setContentsMargins(12, 8, 12, 8)
        c_lay.setSpacing(8)
        outer.addWidget(self.card)

        # ---- Mode A: Ultra-sleek Compact Floating Corner Pill ----
        self.pill_box = QWidget()
        self.pill_box.setStyleSheet("background: transparent;")
        p_lay = QHBoxLayout(self.pill_box)
        p_lay.setContentsMargins(2, 1, 2, 1)
        p_lay.setSpacing(8)

        self.pill_dot = QLabel("🍅")
        self.pill_dot.setStyleSheet("font-size: 14px; background: transparent; border: none;")
        p_lay.addWidget(self.pill_dot)

        self.pill_time_lbl = QLabel("25:00")
        self.pill_time_lbl.setStyleSheet(
            "font-family: 'JetBrains Mono', monospace; font-size: 14px; font-weight: 800; "
            "color: #fff1f2; background: transparent; border: none;"
        )
        p_lay.addWidget(self.pill_time_lbl)

        self.pill_phase_lbl = QLabel("Focus")
        self.pill_phase_lbl.setStyleSheet(
            "font-size: 11px; font-weight: 700; color: #fda4af; background: transparent; border: none;"
        )
        p_lay.addWidget(self.pill_phase_lbl)

        self.pill_play_btn = QPushButton("▶")
        self.pill_play_btn.setFixedSize(26, 26)
        self.pill_play_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.pill_play_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pill_play_btn.setToolTip("Start / Pause Pomodoro")
        self.pill_play_btn.setStyleSheet(
            "QPushButton { background: rgba(244, 63, 94, 72); color: #ffffff; border: 1px solid rgba(253, 164, 175, 130); "
            "border-radius: 13px; font-size: 11px; font-weight: 800; padding: 0; }"
            "QPushButton:hover { background: rgba(244, 63, 94, 145); }"
        )
        self.pill_play_btn.clicked.connect(self._on_primary_action)
        p_lay.addWidget(self.pill_play_btn)

        self.expand_btn = QPushButton("▴")
        self.expand_btn.setFixedSize(24, 24)
        self.expand_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.expand_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.expand_btn.setToolTip("Expand Pomodoro card")
        self.expand_btn.setStyleSheet(
            "QPushButton { background: rgba(255, 255, 255, 18); color: #e2e8f0; border: 1px solid rgba(255, 255, 255, 36); "
            "border-radius: 12px; font-size: 11px; font-weight: 700; padding: 0; }"
            "QPushButton:hover { background: rgba(255, 255, 255, 42); color: #ffffff; }"
        )
        self.expand_btn.clicked.connect(lambda: self.set_compact(False))
        p_lay.addWidget(self.expand_btn)
        c_lay.addWidget(self.pill_box)

        # ---- Mode B: Full Stylish Pomodoro Floating Card ----
        self.full_box = QWidget()
        self.full_box.setStyleSheet("background: transparent;")
        self.full_box.setVisible(False)
        f_lay = QVBoxLayout(self.full_box)
        f_lay.setContentsMargins(4, 4, 4, 4)
        f_lay.setSpacing(10)

        # Top header: Pomodoro badge + cycle dots + minimize + close
        hdr = QHBoxLayout()
        hdr.setSpacing(6)
        self.phase_badge = QLabel("🍅 POMODORO")
        self.phase_badge.setStyleSheet(
            "font-size: 10.5px; font-weight: 800; letter-spacing: 1px; color: #fda4af; "
            "background: rgba(244, 63, 94, 38); border: 1px solid rgba(251, 113, 133, 95); "
            "border-radius: 8px; padding: 3px 8px;"
        )
        hdr.addWidget(self.phase_badge)
        hdr.addStretch(1)

        self.cycle_dots_lbl = QLabel("○○○○")
        self.cycle_dots_lbl.setToolTip("Completed Pomodoro cycles today")
        self.cycle_dots_lbl.setStyleSheet(
            "font-size: 12px; letter-spacing: 2px; color: #fb923c; background: transparent; border: none;"
        )
        hdr.addWidget(self.cycle_dots_lbl)

        self.collapse_btn = QPushButton("▾")
        self.collapse_btn.setFixedSize(24, 24)
        self.collapse_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.collapse_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.collapse_btn.setToolTip("Collapse to compact pill")
        self.collapse_btn.setStyleSheet(
            "QPushButton { background: rgba(255,255,255,16); color: #cbd5e1; border: 1px solid rgba(148,163,184,55); "
            "border-radius: 8px; font-size: 11px; padding: 0; }"
            "QPushButton:hover { background: rgba(255,255,255,36); color: #ffffff; }"
        )
        self.collapse_btn.clicked.connect(lambda: self.set_compact(True))
        hdr.addWidget(self.collapse_btn)

        self.hide_btn = QPushButton("×")
        self.hide_btn.setFixedSize(24, 24)
        self.hide_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.hide_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.hide_btn.setToolTip("Hide from screen (reopen from Tray or Calendar)")
        self.hide_btn.setStyleSheet(
            "QPushButton { background: rgba(255,255,255,14); color: #94a3b8; border: 1px solid rgba(148,163,184,45); "
            "border-radius: 8px; font-size: 14px; font-weight: 700; padding: 0; }"
            "QPushButton:hover { background: rgba(244,63,94,85); color: #ffffff; }"
        )
        self.hide_btn.clicked.connect(self.dismiss_from_screen)
        hdr.addWidget(self.hide_btn)
        f_lay.addLayout(hdr)

        # Center Dial + Info Column
        mid = QHBoxLayout()
        mid.setSpacing(12)
        self.dial = CircularTimerRing(size=84)
        mid.addWidget(self.dial)

        info_col = QVBoxLayout()
        info_col.setSpacing(4)
        self.title_lbl = QLabel("Pomodoro Focus")
        self.title_lbl.setWordWrap(True)
        self.title_lbl.setStyleSheet("font-size: 14px; font-weight: 800; color: #f8fafc; background: transparent; border: none;")
        self.sub_lbl = QLabel("Ready • Press Start")
        self.sub_lbl.setWordWrap(True)
        self.sub_lbl.setStyleSheet("font-size: 11.5px; color: #cbd5e1; background: transparent; border: none;")
        info_col.addWidget(self.title_lbl)
        info_col.addWidget(self.sub_lbl)
        info_col.addStretch(1)
        mid.addLayout(info_col, 1)
        f_lay.addLayout(mid)

        # Preset pills directly on widget (no Spotlight needed!)
        preset_row = QHBoxLayout()
        preset_row.setSpacing(6)
        self.preset_buttons: dict[str, QPushButton] = {}
        for kind, caption, mins, lbl in _PRESETS:
            pbtn = QPushButton(caption)
            pbtn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            pbtn.setCursor(Qt.CursorShape.PointingHandCursor)
            pbtn.clicked.connect(lambda _c=False, k=kind, m=mins, lb=lbl: self.start_preset(k, m, lb))
            preset_row.addWidget(pbtn, 1)
            self.preset_buttons[kind] = pbtn
        f_lay.addLayout(preset_row)

        # Action controls row
        ctrl_row = QHBoxLayout()
        ctrl_row.setSpacing(6)
        self.primary_btn = QPushButton("▶ Start")
        self.primary_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.primary_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.primary_btn.setStyleSheet(
            "QPushButton { background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #f43f5e, stop:1 #fb923c); "
            "color: #ffffff; border: none; border-radius: 10px; padding: 7px 12px; font-size: 12px; font-weight: 800; }"
            "QPushButton:hover { background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #fb7185, stop:1 #fdba74); }"
        )
        self.primary_btn.clicked.connect(self._on_primary_action)
        ctrl_row.addWidget(self.primary_btn, 2)

        self.plus5_btn = QPushButton("+5m")
        self.plus5_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.plus5_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.plus5_btn.setToolTip("Add +5 min to active timer")
        self.plus5_btn.setStyleSheet(
            "QPushButton { background: rgba(255,255,255,18); color: #e2e8f0; border: 1px solid rgba(148,163,184,60); "
            "border-radius: 10px; padding: 7px 9px; font-size: 11.5px; font-weight: 700; }"
            "QPushButton:hover { background: rgba(56,189,248,55); color: #ffffff; }"
        )
        self.plus5_btn.clicked.connect(self._on_plus5)
        ctrl_row.addWidget(self.plus5_btn)

        self.stop_btn = QPushButton("■ Stop")
        self.stop_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.stop_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stop_btn.setStyleSheet(
            "QPushButton { background: rgba(255,255,255,14); color: #fda4af; border: 1px solid rgba(251,113,133,70); "
            "border-radius: 10px; padding: 7px 10px; font-size: 11.5px; font-weight: 700; }"
            "QPushButton:hover { background: rgba(244,63,94,85); color: #ffffff; }"
        )
        self.stop_btn.clicked.connect(self._on_stop)
        ctrl_row.addWidget(self.stop_btn)
        f_lay.addLayout(ctrl_row)

        c_lay.addWidget(self.full_box)

        self._apply_preset_styles()
        self.set_compact(True, reposition=False)
        self.refresh()

    def _apply_preset_styles(self) -> None:
        for kind, btn in self.preset_buttons.items():
            sel = kind == self._selected_kind
            if sel:
                bg = "rgba(52,211,153,68)" if kind == "break" else "rgba(244,63,94,68)"
                bd = "rgba(52,211,153,190)" if kind == "break" else "rgba(251,146,60,190)"
                fg = "#ffffff"
            else:
                bg = "rgba(255,255,255,14)"
                bd = "rgba(148,163,184,50)"
                fg = "#cbd5e1"
            btn.setStyleSheet(
                f"QPushButton {{ background: {bg}; color: {fg}; border: 1px solid {bd}; "
                "border-radius: 9px; padding: 5px 6px; font-size: 11px; font-weight: 700; }"
                "QPushButton:hover { background: rgba(255,255,255,34); color: #ffffff; }"
            )

    def _update_cycle_dots(self) -> None:
        filled = self._completed_cycles % 4
        if self._completed_cycles > 0 and filled == 0:
            filled = 4
        dots = "".join("🍅" if i < filled else "○" for i in range(4))
        self.cycle_dots_lbl.setText(dots)

    def _position_top_right(self) -> None:
        self.adjustSize()
        screen = QApplication.primaryScreen()
        top_pad = 64
        if screen:
            geo = screen.availableGeometry()
            full = screen.geometry()
            top_pad = max(62, (geo.top() - full.top()) + 18)
        if is_wayland_session():
            if not self._ls_ready:
                self._ls_ready = configure_layer_window(
                    self,
                    layer=LAYER_TOP,
                    anchors=ANCHOR_TOP | ANCHOR_RIGHT,
                    margins=(0, top_pad, 18, 0),
                    keyboard=KB_NONE,
                    exclusive_zone=-1,
                    scope="navox-pomodoro",
                )
            return
        if screen:
            g = screen.availableGeometry()
            x = max(g.x() + 12, g.x() + g.width() - self.width() - 18)
            y = g.y() + 18
            self.move(x, y)

    def set_compact(self, compact: bool, reposition: bool = True) -> None:
        self._compact = bool(compact)
        self.pill_box.setVisible(self._compact)
        self.full_box.setVisible(not self._compact)
        if self._compact:
            self.setFixedWidth(212)
            self.card.setFixedWidth(212)
        else:
            self.setFixedWidth(286)
            self.card.setFixedWidth(286)
        self.refresh()
        if reposition:
            self._position_top_right()

    def show_widget(self, *, compact: bool | None = None) -> None:
        self._user_hidden = False
        if compact is not None:
            self.set_compact(compact, reposition=False)
        self._position_top_right()
        self.show()
        self.raise_()
        if not self._ticker.isActive():
            self._ticker.start()

    def toggle_visibility(self) -> None:
        if self.isVisible():
            if self._compact:
                self.set_compact(False)
            else:
                self.dismiss_from_screen()
        else:
            self.show_widget(compact=False)

    @Slot()
    def dismiss_from_screen(self) -> None:
        self._user_hidden = True
        self._ticker.stop()
        self.hide()
        self.closed.emit()

    def mark_owned_timer(self, timer_id: int) -> None:
        self._pomodoro_owned_ids.add(int(timer_id))

    def start_preset(self, kind: str, minutes: int, label: str) -> None:
        self._user_hidden = False
        self._just_finished_label = ""
        self._selected_kind = kind
        self._selected_minutes = max(1, int(minutes))
        self._selected_label = label
        self._apply_preset_styles()
        if self._active_timer_id is not None:
            self.cancel_timer_requested.emit(int(self._active_timer_id))
        self.start_timer_requested.emit(self._selected_minutes * 60.0, label, kind != "break")
        self.show_widget()

    @Slot()
    def _on_primary_action(self) -> None:
        timers = self._get_timers_fn()
        if timers:
            tid = int(timers[0]["id"])
            self.pause_timer_requested.emit(tid)
            QTimer.singleShot(40, self.refresh)
            return
        self.start_preset(self._selected_kind, self._selected_minutes, self._selected_label)

    @Slot()
    def _on_plus5(self) -> None:
        if self._active_timer_id is not None:
            self.adjust_timer_requested.emit(int(self._active_timer_id), 300.0)
            QTimer.singleShot(40, self.refresh)

    @Slot()
    def _on_stop(self) -> None:
        self._just_finished_label = ""
        if self._active_timer_id is not None:
            self.cancel_timer_requested.emit(int(self._active_timer_id))
        self._active_timer_id = None
        self.refresh()

    def on_timer_completed(self, timer_info: dict[str, Any]) -> None:
        lbl = str(timer_info.get("label") or "")
        low = lbl.lower()
        is_break = "break" in low or "tanaffus" in low
        if not is_break:
            self._completed_cycles += 1
            self._update_cycle_dots()
            self._selected_kind = "break"
            self._selected_minutes = 5
            self._selected_label = "Break"
        else:
            self._selected_kind = "focus"
            self._selected_minutes = 25
            self._selected_label = "Pomodoro Focus"
        self._just_finished_label = f"✓ {lbl} completed!"
        self._apply_preset_styles()
        self.refresh()
        self.show_widget(compact=False)

    @Slot(list)
    def on_timers_snapshot(self, timers: list[dict[str, Any]]) -> None:
        if not timers:
            self._user_hidden = False
        elif not self._user_hidden and not self.isVisible():
            self.show_widget(compact=True)
        self.refresh(timers)

    @Slot()
    def refresh(self, timers_override: list[dict[str, Any]] | None = None) -> None:
        timers = timers_override if timers_override is not None else self._get_timers_fn()
        self._update_cycle_dots()

        if timers:
            t = timers[0]
            self._active_timer_id = int(t["id"])
            rem = float(t.get("remaining_seconds") or 0.0)
            dur = max(1.0, float(t.get("duration_seconds") or 1.0))
            paused = bool(t.get("paused"))
            lbl = str(t.get("label") or "Timer")
            is_break = "break" in lbl.lower() or "tanaffus" in lbl.lower()
            clock_txt = _fmt_clock(rem)
            frac = max(0.0, min(1.0, rem / dur))
            urgent = (not paused) and rem <= 10.0

            mode_kind = "paused" if paused else ("break" if is_break else "focus")
            self.card.set_visual_mode(mode_kind, self._compact)
            self.dial.set_progress(frac, clock_txt, paused=paused, urgent=urgent)

            self.pill_dot.setText("☕" if is_break else ("⏸" if paused else "🍅"))
            self.pill_time_lbl.setText(clock_txt)
            short_lbl = "Paused" if paused else (lbl[:11] if len(lbl) > 11 else lbl)
            self.pill_phase_lbl.setText(short_lbl)
            self.pill_play_btn.setText("▶" if paused else "⏸")

            self.phase_badge.setText("☕ BREAK" if is_break else ("⏸ PAUSED" if paused else "🍅 FOCUS"))
            self.title_lbl.setText(lbl)
            self.sub_lbl.setText("Paused" if paused else f"Active • {int(round(dur / 60.0))} min total")
            self.primary_btn.setText("▶ Resume" if paused else "⏸ Pause")
            self.plus5_btn.setEnabled(True)
            self.stop_btn.setEnabled(True)
            if self.isVisible() and not self._ticker.isActive():
                self._ticker.start()
            return

        # Idle Pomodoro state
        self._active_timer_id = None
        if self._ticker.isActive():
            self._ticker.stop()
        preset_clock = _fmt_clock(self._selected_minutes * 60.0)
        is_brk = self._selected_kind == "break"
        mode_kind = "done" if self._just_finished_label else ("break" if is_brk else "focus")
        self.card.set_visual_mode(mode_kind, self._compact)
        self.dial.set_progress(1.0, preset_clock, paused=False, urgent=False)

        self.pill_dot.setText("☕" if is_brk else "🍅")
        self.pill_time_lbl.setText(preset_clock)
        self.pill_phase_lbl.setText("Break" if is_brk else f"{self._selected_minutes}m")
        self.pill_play_btn.setText("▶")

        self.phase_badge.setText("✓ DONE" if self._just_finished_label else ("☕ BREAK" if is_brk else "🍅 POMODORO"))
        self.title_lbl.setText(self._selected_label)
        self.sub_lbl.setText(self._just_finished_label or f"{self._selected_minutes} min • One-click start")
        self.primary_btn.setText("☕ Start Break" if is_brk else "▶ Start Focus")
        self.plus5_btn.setEnabled(False)
        self.stop_btn.setEnabled(False)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if not is_wayland_session() and event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if not is_wayland_session() and self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_offset = None
        super().mouseReleaseEvent(event)
