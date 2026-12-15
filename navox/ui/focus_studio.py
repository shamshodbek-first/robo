"""Pro Liquid-Glass Active-Recall IELTS Vocabulary Gate, Focus Calendar & Vocab Studio UI."""

from __future__ import annotations

import calendar
from datetime import date, timedelta
from html import escape
import math
import os
import shutil
import subprocess
import threading
import time
from typing import Any

from PySide6.QtCore import (
    QEasingCurve,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRectF,
    Qt,
    QTimer,
    Signal,
    Slot,
)
from PySide6.QtGui import QColor, QImage, QKeyEvent, QLinearGradient, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QBoxLayout,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from navox.core.focus_coach import FocusCoachEngine
from navox.core.native_bridge import (
    ANCHOR_BOTTOM,
    ANCHOR_LEFT,
    ANCHOR_RIGHT,
    ANCHOR_TOP,
    KB_ON_DEMAND,
    LAYER_TOP,
    configure_layer_window,
    is_wayland_session,
    render_gate_card_native,
)
from navox.ui.icons import make_icon


def _format_interval(sec: float) -> str:
    s = max(60, int(round(sec)))
    if s < 3600:
        return f"{max(1, s // 60)} min"
    if s < 86400:
        return f"{max(1, s // 3600)} hr"
    return f"{max(1, s // 86400)} day(s)"


def _animate_fade(_widget: QWidget, duration_ms: int = 240, start_opacity: float = 0.0) -> None:
    """No-op: avoid QGraphicsOpacityEffect so Wayland child coordinates never drift or freeze."""
    return


def _speak_word_async(text: str) -> None:
    """Pronounce English word cleanly via system TTS if available."""
    clean = " ".join((text or "").strip().split())
    if not clean:
        return

    def _run() -> None:
        for exe, args in (
            ("espeak-ng", ["-v", "en-us", "-s", "145", clean]),
            ("espeak", ["-v", "en-us", "-s", "145", clean]),
            ("spd-say", ["-l", "en", clean]),
        ):
            path = shutil.which(exe)
            if path:
                try:
                    subprocess.run([path, *args], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=6)
                except Exception:
                    pass
                return

    threading.Thread(target=_run, daemon=True).start()


class _AuroraGateCard(QFrame):
    """C++20 native QPainter card with cached QPixmap so keystrokes & cursor blinks paint in <0.1ms."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._phase = 0.35
        self._flash_color: QColor | None = None
        self._cache_img: QImage | None = None
        self._bg_pixmap: QPixmap | None = None
        self._bg_key: tuple[int, int, int, int] | None = None
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

    def flash(self, color: QColor, duration_ms: int = 320) -> None:
        self._flash_color = color
        self.update()
        QTimer.singleShot(duration_ms, self._clear_flash)

    def _clear_flash(self) -> None:
        self._flash_color = None
        self.update()

    def _build_cached_pixmap(self, w: int, h: int, flash_rgb: int, flash_alpha: float) -> QPixmap:
        if self._cache_img is None or self._cache_img.size() != self.size():
            self._cache_img = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
        buf = self._cache_img.bits()
        ptr = int(buf.__int__()) if hasattr(buf, "__int__") else 0
        if not ptr:
            try:
                import ctypes as _ct

                ptr = _ct.addressof((_ct.c_ubyte * self._cache_img.sizeInBytes()).from_buffer(buf))
            except Exception:
                ptr = 0
        if ptr and render_gate_card_native(w, h, self._phase, flash_rgb, flash_alpha, ptr, self._cache_img.bytesPerLine()):
            return QPixmap.fromImage(self._cache_img)

        self._cache_img.fill(Qt.GlobalColor.transparent)
        p = QPainter(self._cache_img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        outer = QRectF(0.0, 0.0, float(w), float(h)).adjusted(6.0, 6.0, -6.0, -6.0)
        for pad, alpha in ((5.0, 26), (3.0, 50), (1.5, 84)):
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(3, 6, 16, alpha))
            p.drawRoundedRect(outer.adjusted(-pad, -pad + 2.0, pad, pad + 3.0), 25.0, 25.0)
        bg = QLinearGradient(outer.topLeft(), outer.bottomRight())
        bg.setColorAt(0.0, QColor(20, 30, 58, 245))
        bg.setColorAt(1.0, QColor(28, 22, 56, 245))
        p.setBrush(bg)
        p.drawRoundedRect(outer, 22.0, 22.0)
        if self._flash_color is not None:
            p.setPen(QPen(self._flash_color, 2.5))
        else:
            border_grad = QLinearGradient(outer.topLeft(), outer.bottomRight())
            border_grad.setColorAt(0.0, QColor(56, 189, 248, 215))
            border_grad.setColorAt(0.5, QColor(192, 132, 252, 215))
            border_grad.setColorAt(1.0, QColor(52, 211, 153, 215))
            p.setPen(QPen(border_grad, 2.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(outer, 22.0, 22.0)
        p.end()
        return QPixmap.fromImage(self._cache_img)

    def paintEvent(self, _event) -> None:
        w, h = self.width(), self.height()
        if w < 64 or h < 64:
            return
        flash_rgb = 0
        flash_alpha_i = 0
        if self._flash_color is not None:
            flash_rgb = (
                (self._flash_color.red() << 16)
                | (self._flash_color.green() << 8)
                | self._flash_color.blue()
            )
            flash_alpha_i = self._flash_color.alpha()
        key = (w, h, flash_rgb, flash_alpha_i)
        if self._bg_pixmap is None or self._bg_key != key:
            self._bg_pixmap = self._build_cached_pixmap(w, h, flash_rgb, flash_alpha_i / 255.0)
            self._bg_key = key
        p = QPainter(self)
        p.drawPixmap(0, 0, self._bg_pixmap)
        p.end()


class FocusGateOverlay(QWidget):
    """Cognitive Active-Recall IELTS Gate with clean 2-page QStackedWidget (Learn -> Recall) and Timed Batch Sprints."""

    solved = Signal(dict)
    snoozed = Signal(int)
    batch_finished = Signal(dict)
    closed = Signal()
    _eval_ai_done = Signal(dict)

    def __init__(
        self,
        coach: FocusCoachEngine,
        apple_suite: Any = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.coach = coach
        self.apple = apple_suite
        self._challenge: dict[str, Any] | None = None
        self._attempts = 0
        self._hint_step = 0
        self._revealed = False
        self._allow_ahead = False
        self._continuous = False
        self._session_done = 0
        self._batch_total_sec = 0
        self._batch_rem_sec = 0
        self._batch_title = "Vocab Batch"
        self._batch_logged = False
        self._seen_ids: set[int] = set()
        self._ls_ready = False

        self.setWindowTitle("Navox Active Recall Gate")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Window
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedWidth(760)

        self._snooze_unlock_timer = QTimer(self)
        self._snooze_unlock_timer.setSingleShot(True)
        self._snooze_unlock_timer.setInterval(12000)
        self._snooze_unlock_timer.timeout.connect(self._unlock_snooze)

        self._batch_timer = QTimer(self)
        self._batch_timer.setInterval(1000)
        self._batch_timer.timeout.connect(self._tick_batch_timer)
        self._eval_ai_done.connect(self._on_eval_done)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 8, 10, 8)
        outer.setSpacing(0)

        self.card = _AuroraGateCard()
        self.card.setObjectName("vocabGateCard")
        self.card.setFixedWidth(740)
        self.card.setStyleSheet("QLabel { color: #f8fafc; background: transparent; border: none; }")
        c_lay = QVBoxLayout(self.card)
        c_lay.setContentsMargins(26, 22, 26, 22)
        c_lay.setSpacing(13)

        # Header
        hdr = QHBoxLayout()
        hdr.setSpacing(10)
        badge_icon = QLabel()
        badge_icon.setPixmap(make_icon("sparkles", "#c084fc", 20).pixmap(20, 20))
        hdr.addWidget(badge_icon)
        self.mode_title_lbl = QLabel("ACTIVE RECALL • IELTS GATE")
        self.mode_title_lbl.setStyleSheet("font-size: 11.5px; font-weight: 800; letter-spacing: 1.4px; color: #d8b4fe;")
        hdr.addWidget(self.mode_title_lbl)
        hdr.addStretch(1)

        self.speak_btn = QPushButton("Listen")
        self.speak_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.speak_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.speak_btn.setFixedHeight(28)
        self.speak_btn.setStyleSheet(
            "QPushButton { background: rgba(56,189,248,38); color: #e0f2fe; border: 1px solid rgba(125,211,252,110); "
            "border-radius: 9px; padding: 0 11px; font-size: 11.5px; font-weight: 700; }"
            "QPushButton:hover { background: rgba(56,189,248,80); color: #ffffff; }"
        )
        self.speak_btn.clicked.connect(self._pronounce_current)
        hdr.addWidget(self.speak_btn)

        self.pin_btn = QPushButton("☆ Hard")
        self.pin_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pin_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.pin_btn.setFixedHeight(28)
        self.pin_btn.setToolTip("Mark as hard — prioritized first during reviews")
        self.pin_btn.clicked.connect(self._toggle_current_pin)
        hdr.addWidget(self.pin_btn)

        self.known_btn = QPushButton("✓ Known")
        self.known_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.known_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.known_btn.setFixedHeight(28)
        self.known_btn.setToolTip("Already know it — defer for 7 days and move to next")
        self.known_btn.setStyleSheet(
            "QPushButton { background: rgba(16,185,129,34); color: #a7f3d0; border: 1px solid rgba(52,211,153,95); "
            "border-radius: 9px; padding: 0 10px; font-size: 11.5px; font-weight: 700; }"
            "QPushButton:hover { background: rgba(16,185,129,80); color: #ffffff; }"
        )
        self.known_btn.clicked.connect(self._mark_current_known)
        hdr.addWidget(self.known_btn)

        self.batch_timer_lbl = QLabel("⏱ 10:00")
        self.batch_timer_lbl.setVisible(False)
        self.batch_timer_lbl.setStyleSheet(
            "background: rgba(245, 158, 11, 46); color: #fde68a; "
            "border: 1.5px solid rgba(251, 191, 36, 135); border-radius: 9px; "
            "padding: 4px 11px; font-size: 11.5px; font-weight: 800;"
        )
        hdr.addWidget(self.batch_timer_lbl)

        self.meta_pill = QLabel("Due: 0")
        self.meta_pill.setStyleSheet(
            "background: rgba(52, 211, 153, 34); color: #a7f3d0; "
            "border: 1px solid rgba(52, 211, 153, 105); border-radius: 9px; "
            "padding: 4px 11px; font-size: 11px; font-weight: 700;"
        )
        hdr.addWidget(self.meta_pill)

        self.close_btn = QPushButton("×")
        self.close_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.close_btn.setFixedSize(28, 28)
        self.close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_btn.setToolTip("Close")
        self.close_btn.setStyleSheet(
            "QPushButton { background: rgba(255,255,255,14); color: #cbd5e1; border: 1px solid rgba(148,163,184,55); "
            "border-radius: 9px; padding: 0px; font-size: 16px; font-weight: 700; }"
            "QPushButton:hover { background: rgba(244,63,94,95); color: #ffffff; border-color: #fb7185; }"
        )
        self.close_btn.clicked.connect(self._on_snooze)
        hdr.addWidget(self.close_btn)
        c_lay.addLayout(hdr)

        # ---- QStackedWidget cleanly separates LEARN mode (0) and RECALL mode (1) ----
        self.stage_stack = QStackedWidget()
        c_lay.addWidget(self.stage_stack)

        # Page 0: Learn / Study Card
        self.teach_box = QFrame()
        self.teach_box.setObjectName("teachBox")
        self.teach_box.setStyleSheet(
            "QFrame#teachBox { background: rgba(30, 42, 74, 215); border: 1px solid rgba(192, 132, 252, 110); border-radius: 18px; }"
        )
        tb_lay = QVBoxLayout(self.teach_box)
        tb_lay.setContentsMargins(20, 18, 20, 18)
        tb_lay.setSpacing(11)

        word_top = QHBoxLayout()
        word_top.setSpacing(10)
        self.teach_word_lbl = QLabel("")
        self.teach_word_lbl.setStyleSheet("font-size: 26px; font-weight: 800; color: #ffffff; border: none; background: transparent;")
        self.teach_pos_lbl = QLabel("")
        self.teach_pos_lbl.setStyleSheet(
            "background: rgba(236, 72, 153, 55); color: #fbcfe8; border: 1px solid rgba(244, 114, 182, 110); "
            "border-radius: 8px; padding: 3px 10px; font-size: 11px; font-weight: 700;"
        )
        word_top.addWidget(self.teach_word_lbl)
        word_top.addWidget(self.teach_pos_lbl)
        self.teach_pron_lbl = QLabel("")
        self.teach_pron_lbl.setStyleSheet(
            "background: rgba(56, 189, 248, 36); color: #bae6fd; border: 1px solid rgba(125, 211, 252, 95); "
            "border-radius: 9px; padding: 4px 11px; font-size: 13px; font-weight: 700;"
        )
        word_top.addWidget(self.teach_pron_lbl)
        word_top.addStretch(1)
        tb_lay.addLayout(word_top)

        self.teach_uz_lbl = QLabel("")
        self.teach_uz_lbl.setWordWrap(True)
        self.teach_uz_lbl.setStyleSheet(
            "background: rgba(56, 189, 248, 34); color: #bae6fd; border: 1px solid rgba(56, 189, 248, 80); "
            "border-radius: 11px; padding: 10px 13px; font-size: 15px; font-weight: 700;"
        )
        tb_lay.addWidget(self.teach_uz_lbl)

        self.teach_en_lbl = QLabel("")
        self.teach_en_lbl.setWordWrap(True)
        self.teach_en_lbl.setStyleSheet("font-size: 13px; color: #e2e8f0; padding: 2px 4px; border: none; background: transparent;")
        tb_lay.addWidget(self.teach_en_lbl)

        self.teach_coll_lbl = QLabel("")
        self.teach_coll_lbl.setWordWrap(True)
        self.teach_coll_lbl.setStyleSheet(
            "background: rgba(16, 185, 129, 30); color: #a7f3d0; border-radius: 9px; "
            "padding: 8px 12px; font-size: 12.5px; font-weight: 600; border: none;"
        )
        tb_lay.addWidget(self.teach_coll_lbl)

        self.teach_ex_lbl = QLabel("")
        self.teach_ex_lbl.setWordWrap(True)
        self.teach_ex_lbl.setStyleSheet(
            "background: rgba(255, 255, 255, 14); border: 1px solid rgba(255,255,255,28); "
            "border-radius: 11px; padding: 10px 13px; font-size: 13.5px; color: #ffffff;"
        )
        tb_lay.addWidget(self.teach_ex_lbl)

        self.teach_mnem_lbl = QLabel("")
        self.teach_mnem_lbl.setWordWrap(True)
        self.teach_mnem_lbl.setStyleSheet(
            "background: rgba(245, 158, 11, 28); color: #fde68a; border: 1px solid rgba(251, 191, 36, 75); "
            "border-radius: 10px; padding: 8px 12px; font-size: 12.5px; font-weight: 600;"
        )
        tb_lay.addWidget(self.teach_mnem_lbl)

        self.start_recall_btn = QPushButton("Got It -> Practice Recall Now")
        self.start_recall_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.start_recall_btn.setFixedHeight(40)
        self.start_recall_btn.setStyleSheet(
            "QPushButton { background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #7c3aed, stop:1 #2563eb); "
            "color: #ffffff; border: 1px solid rgba(216, 180, 254, 175); border-radius: 11px; font-size: 13.5px; font-weight: 700; }"
            "QPushButton:hover { background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #8b5cf6, stop:1 #3b82f6); }"
        )
        self.start_recall_btn.clicked.connect(self._switch_to_recall)
        tb_lay.addWidget(self.start_recall_btn)
        self.stage_stack.addWidget(self.teach_box)

        # Page 1: Active Recall & Production Page
        self.recall_box = QFrame()
        self.recall_box.setObjectName("recallBox")
        self.recall_box.setStyleSheet("QFrame#recallBox { background: transparent; border: none; }")
        rb_lay = QVBoxLayout(self.recall_box)
        rb_lay.setContentsMargins(0, 0, 0, 0)
        rb_lay.setSpacing(12)

        self.uz_lbl = QLabel("")
        self.uz_lbl.setWordWrap(True)
        self.uz_lbl.setStyleSheet(
            "background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 rgba(168,85,247,55), stop:1 rgba(56,189,248,45)); "
            "color: #ffffff; border: 1px solid rgba(192, 132, 252, 110); border-radius: 13px; "
            "padding: 12px 15px; font-size: 15px; font-weight: 700;"
        )
        rb_lay.addWidget(self.uz_lbl)

        self.en_lbl = QLabel("")
        self.en_lbl.setWordWrap(True)
        self.en_lbl.setStyleSheet("font-size: 13px; color: #cbd5e1; font-style: italic; padding: 0 4px;")
        rb_lay.addWidget(self.en_lbl)

        self.cloze_lbl = QLabel("")
        self.cloze_lbl.setWordWrap(True)
        self.cloze_lbl.setStyleSheet(
            "background: rgba(255, 255, 255, 16); color: #ffffff; "
            "border: 1px solid rgba(125, 211, 252, 65); border-radius: 14px; "
            "padding: 14px 16px; font-size: 15.5px; font-weight: 500;"
        )
        rb_lay.addWidget(self.cloze_lbl)

        self.coll_hint_lbl = QLabel("")
        self.coll_hint_lbl.setWordWrap(True)
        self.coll_hint_lbl.setStyleSheet("font-size: 12px; color: #6ee7b7; font-weight: 600; padding: 0 4px;")
        rb_lay.addWidget(self.coll_hint_lbl)

        # Inline reveal banner (shown ONLY if user presses Eslat / O'rgat on Recall page)
        self.inline_reveal_lbl = QLabel("")
        self.inline_reveal_lbl.setWordWrap(True)
        self.inline_reveal_lbl.setVisible(False)
        self.inline_reveal_lbl.setStyleSheet(
            "background: rgba(245, 158, 11, 32); color: #fde68a; border: 1px solid rgba(251, 191, 36, 95); "
            "border-radius: 12px; padding: 10px 13px; font-size: 13px; font-weight: 600;"
        )
        rb_lay.addWidget(self.inline_reveal_lbl)

        inp_row = QHBoxLayout()
        inp_row.setSpacing(10)
        self.answer_edit = QLineEdit()
        self.answer_edit.setPlaceholderText("Type the word or collocation (or write a sentence and press Enter)...")
        self.answer_edit.setStyleSheet(
            "QLineEdit { background: rgba(26, 38, 68, 225); color: #ffffff; "
            "border: 1.5px solid rgba(125, 211, 252, 105); border-radius: 12px; "
            "padding: 11px 14px; font-size: 14.5px; font-weight: 600; }"
            "QLineEdit:focus { border: 2px solid #38bdf8; background: rgba(30, 44, 78, 240); }"
        )
        self.answer_edit.returnPressed.connect(self._submit_typed)
        inp_row.addWidget(self.answer_edit, 1)

        self.check_btn = QPushButton("Check")
        self.check_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.check_btn.setFixedHeight(44)
        self.check_btn.setStyleSheet(
            "QPushButton { background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #0ea5e9, stop:1 #2563eb); color: #ffffff; "
            "border: 1px solid rgba(186, 230, 253, 180); border-radius: 12px; padding: 0 22px; font-size: 14px; font-weight: 700; }"
            "QPushButton:hover { background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #38bdf8, stop:1 #3b82f6); }"
        )
        self.check_btn.clicked.connect(self._submit_typed)
        inp_row.addWidget(self.check_btn)
        rb_lay.addLayout(inp_row)

        helper_row = QHBoxLayout()
        helper_row.setSpacing(8)

        self.hint_btn = QPushButton("Hint")
        self.hint_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.hint_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.hint_btn.setStyleSheet(
            "QPushButton { background: rgba(56,189,248,30); color: #bae6fd; border: 1px solid rgba(125,211,252,85); "
            "border-radius: 9px; padding: 6px 12px; font-size: 12px; font-weight: 600; }"
            "QPushButton:hover { background: rgba(56,189,248,65); }"
        )
        self.hint_btn.clicked.connect(self._show_next_hint)
        helper_row.addWidget(self.hint_btn)

        self.reveal_btn = QPushButton("Reveal / Study")
        self.reveal_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.reveal_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reveal_btn.setStyleSheet(
            "QPushButton { background: rgba(245,158,11,36); color: #fde68a; border: 1px solid rgba(251,191,36,95); "
            "border-radius: 9px; padding: 6px 12px; font-size: 12px; font-weight: 600; }"
            "QPushButton:hover { background: rgba(245,158,11,72); }"
        )
        self.reveal_btn.clicked.connect(self._reveal_and_retype)
        helper_row.addWidget(self.reveal_btn)

        self.feedback_lbl = QLabel("No multiple choice — type from memory!")
        self.feedback_lbl.setWordWrap(True)
        self.feedback_lbl.setStyleSheet("font-size: 12.5px; color: #cbd5e1; font-weight: 600; padding: 0 4px;")
        helper_row.addWidget(self.feedback_lbl, 1)

        self.snooze_btn = QPushButton("Wait 12s...")
        self.snooze_btn.setEnabled(False)
        self.snooze_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.snooze_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.snooze_btn.setStyleSheet(
            "QPushButton { background: transparent; color: #64748b; border: 1px solid rgba(148,163,184,45); "
            "border-radius: 9px; padding: 6px 11px; font-size: 11px; }"
            "QPushButton:enabled { color: #e2e8f0; border-color: rgba(148,163,184,110); }"
            "QPushButton:enabled:hover { background: rgba(255,255,255,22); }"
        )
        self.snooze_btn.clicked.connect(self._on_snooze)
        helper_row.addWidget(self.snooze_btn)
        rb_lay.addLayout(helper_row)

        self.stage_stack.addWidget(self.recall_box)

        outer.addWidget(self.card)

    @Slot()
    def _unlock_snooze(self) -> None:
        self.snooze_btn.setText("Close" if self._allow_ahead else "Snooze 10m")
        self.snooze_btn.setEnabled(True)

    def _pronounce_current(self) -> None:
        if self._challenge:
            _speak_word_async(str(self._challenge.get("word") or ""))

    def _shake_card(self) -> None:
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            return
        start = self.card.pos()
        anim = QPropertyAnimation(self.card, b"pos", self.card)
        anim.setDuration(220)
        anim.setKeyValueAt(0.0, start)
        anim.setKeyValueAt(0.25, start + QPoint(-8, 0))
        anim.setKeyValueAt(0.55, start + QPoint(7, 0))
        anim.setKeyValueAt(1.0, start)
        self._shake_anim = anim
        anim.start()

    def _populate_teach_box(self, ch: dict[str, Any]) -> None:
        self.teach_word_lbl.setText(ch["word"])
        pos = ch.get("part_of_speech") or "word"
        self.teach_pos_lbl.setText(pos)
        pron = str(ch.get("pronunciation") or "").strip()
        self.teach_pron_lbl.setText(f"US: {pron}" if pron else "")
        self.teach_pron_lbl.setVisible(bool(pron))
        self.teach_uz_lbl.setText(f"Meaning: {ch['uzbek']}")
        self.teach_en_lbl.setText(f"Definition: {ch['meaning_en']}" if ch.get("meaning_en") else "")
        self.teach_en_lbl.setVisible(bool(ch.get("meaning_en")))
        coll = str(ch.get("collocations") or "").strip()
        self.teach_coll_lbl.setText(f"Learn with collocations:  {coll}" if coll else "")
        self.teach_coll_lbl.setVisible(bool(coll))
        ex = ch.get("example") or ""
        self.teach_ex_lbl.setText(f"Example: {ex}" if ex else "")
        self.teach_ex_lbl.setVisible(bool(ex))
        mn = ch.get("mnemonic") or ""
        self.teach_mnem_lbl.setText(f"Memory Hook: {mn}" if mn else "")
        self.teach_mnem_lbl.setVisible(bool(mn))

    def _switch_to_recall(self) -> None:
        self.stage_stack.setCurrentIndex(1)
        self.speak_btn.setVisible(False)
        self.answer_edit.setFocus()
        self.feedback_lbl.setStyleSheet("font-size: 12.5px; color: #7dd3fc; font-weight: 600;")
        self.feedback_lbl.setText("Type the word or full collocation and press Enter!")

    def _show_next_hint(self) -> None:
        if self._challenge is None:
            return
        self._hint_step += 1
        h = self._challenge["hint"] if self._hint_step == 1 else self._challenge.get("hint_strong", self._challenge["hint"])
        self.feedback_lbl.setStyleSheet("font-size: 13px; color: #fbbf24; font-weight: 700;")
        self.feedback_lbl.setText(f"Hint: {h}")
        self.answer_edit.setFocus()

    def _reveal_and_retype(self) -> None:
        if self._challenge is None:
            return
        self._revealed = True
        self._attempts = max(self._attempts + 1, 3)
        ch = self._challenge
        pron = f"  <span style='color:#7dd3fc;'>(US: {escape(str(ch['pronunciation']))})</span>" if ch.get("pronunciation") else ""
        parts = [f"<b>{escape(ch['word'])}</b>{pron} — {escape(ch['uzbek'])}"]
        if ch.get("example"):
            parts.append(f"Example: {escape(ch['example'])}")
        if ch.get("mnemonic"):
            parts.append(f"Memory Hook: {escape(ch['mnemonic'])}")
        self.inline_reveal_lbl.setText("<br>".join(parts))
        self.inline_reveal_lbl.setVisible(True)
        self.feedback_lbl.setStyleSheet("font-size: 12.5px; color: #fde68a; font-weight: 700;")
        self.feedback_lbl.setText(f"Review the card and type '{ch['word']}' to confirm.")
        self.answer_edit.clear()
        self.answer_edit.setFocus()

    def _apply_pin_visual(self, prio: int) -> None:
        if prio > 0:
            self.pin_btn.setText("★ Hard")
            self.pin_btn.setStyleSheet(
                "QPushButton { background: rgba(245,158,11,90); color: #fef08a; border: 1.5px solid #fbbf24; "
                "border-radius: 9px; padding: 0 10px; font-size: 11.5px; font-weight: 800; }"
                "QPushButton:hover { background: rgba(245,158,11,130); color: #ffffff; }"
            )
        else:
            self.pin_btn.setText("☆ Hard")
            self.pin_btn.setStyleSheet(
                "QPushButton { background: rgba(255,255,255,14); color: #cbd5e1; border: 1px solid rgba(148,163,184,55); "
                "border-radius: 9px; padding: 0 10px; font-size: 11.5px; font-weight: 700; }"
                "QPushButton:hover { background: rgba(245,158,11,45); color: #fde68a; border-color: #fbbf24; }"
            )

    def _toggle_current_pin(self) -> None:
        if self._challenge is None:
            return
        cid = int(self._challenge["card_id"])
        new_p = 0 if int(self._challenge.get("priority") or 0) > 0 else 1
        self.coach.set_vocab_priority(cid, new_p)
        self._challenge["priority"] = new_p
        self._apply_pin_visual(new_p)
        msg = (
            f"★ '{self._challenge['word']}' pinned to Hard Words — it will appear first!"
            if new_p > 0
            else f"'{self._challenge['word']}' returned to normal queue."
        )
        self.feedback_lbl.setStyleSheet("font-size: 12.5px; color: #fde68a; font-weight: 700;")
        self.feedback_lbl.setText(msg)
        self.solved.emit({"card_id": cid, "priority": new_p, "pin_only": True})

    def _mark_current_known(self) -> None:
        if self._challenge is None:
            return
        cid = int(self._challenge["card_id"])
        res = self.coach.mark_vocab_known(cid)
        self._seen_ids.add(cid)
        self._session_done += 1
        payload = res or {"card_id": cid, "known": True}
        self.solved.emit(payload)
        if self._continuous:
            self._advance_next_card()
        else:
            self._snooze_unlock_timer.stop()
            self._challenge = None
            self.hide()

    def _advance_next_card(self) -> None:
        nxt = self.coach.get_due_vocab_card(allow_ahead=True, exclude_ids=self._seen_ids)
        if nxt is None:
            self._challenge = None
            self.hide()
            return
        if int(nxt["id"]) in self._seen_ids and len(self._seen_ids) >= max(1, self.coach.vocab_stats()["total"]):
            self._seen_ids.clear()
        self._load_card(nxt)

    def _update_batch_timer_ui(self) -> None:
        if self._batch_total_sec <= 0:
            self.batch_timer_lbl.setVisible(False)
            return
        rem = max(0, int(self._batch_rem_sec))
        mins, secs = divmod(rem, 60)
        self.batch_timer_lbl.setText(f"⏱ {mins:02d}:{secs:02d}")
        self.batch_timer_lbl.setVisible(True)

    def _tick_batch_timer(self) -> None:
        if self._batch_total_sec <= 0 or self._batch_logged:
            self._batch_timer.stop()
            return
        self._batch_rem_sec = max(0, self._batch_rem_sec - 1)
        self._update_batch_timer_ui()
        if self._batch_rem_sec <= 0:
            self._finish_batch_sprint()

    def _finish_batch_sprint(self) -> None:
        self._batch_timer.stop()
        if self._batch_logged or self._batch_total_sec <= 0:
            return
        self._batch_logged = True
        mins = max(1, (self._batch_total_sec + 59) // 60)
        rec = self.coach.record_focus_session(title=self._batch_title, duration_minutes=mins)
        payload = {
            "title": self._batch_title,
            "minutes": mins,
            "solved": self._session_done,
            "streak": rec.get("streak", 0),
        }
        self._challenge = None
        self.hide()
        self.batch_finished.emit(payload)

    def show_challenge(
        self,
        allow_ahead: bool = False,
        card: dict[str, Any] | None = None,
        continuous: bool = False,
        batch_minutes: int = 0,
    ) -> bool:
        b_mins = max(0, int(batch_minutes or 0))
        self._continuous = bool(continuous or b_mins > 0)
        self._session_done = 0
        self._seen_ids.clear()
        self._batch_logged = False
        self._batch_total_sec = b_mins * 60
        self._batch_rem_sec = self._batch_total_sec
        self._batch_title = f"Vocab Batch ({b_mins}m)" if b_mins > 0 else "Vocab Batch"
        self._update_batch_timer_ui()
        if self._batch_total_sec > 0:
            self._batch_timer.start()
        else:
            self._batch_timer.stop()

        self._allow_ahead = bool(allow_ahead or card is not None or self._continuous)
        target_card = card or self.coach.get_due_vocab_card(allow_ahead=self._allow_ahead)
        if target_card is None:
            self._batch_timer.stop()
            return False
        return self._load_card(target_card)

    def _load_card(self, target_card: dict[str, Any]) -> bool:
        ch = self.coach.build_vocab_challenge(target_card)
        self._challenge = ch
        self._attempts = 0
        self._hint_step = 0
        self._revealed = False

        stats = self.coach.vocab_stats()
        stage_mode = ch.get("stage_mode", "cloze_type")
        stage_badge = {
            "learn": "New • Learn",
            "cloze_type": "Recall • Cloze",
            "production": "Mastery • Sentence",
        }.get(stage_mode, "Review")
        sess_txt = f"Session: {self._session_done + 1}  •  " if self._continuous else ""
        self.mode_title_lbl.setText(
            "DEEP PRODUCTION • WRITE A WORD OR SENTENCE"
            if stage_mode == "production"
            else ("LEARN NEW VOCABULARY" if stage_mode == "learn" else "ACTIVE RECALL • IELTS GATE")
        )
        self.meta_pill.setText(f"{sess_txt}{stage_badge}  •  Due: {stats['due']}  •  {stats['mastered']}/{stats['total']}")
        self._apply_pin_visual(int(ch.get("priority") or 0))
        self.known_btn.setVisible(self._allow_ahead)

        self.uz_lbl.setText(f"Meaning: {ch['uzbek']}")
        self.en_lbl.setText(f"Definition: {ch['meaning_en']}" if ch["meaning_en"] else "")
        self.en_lbl.setVisible(bool(ch["meaning_en"]))
        self.cloze_lbl.setText(ch["cloze"])
        coll_cue = str(ch.get("collocation_cue") or "").strip()
        coll = str(ch.get("collocations") or "").strip()
        if coll_cue:
            self.coll_hint_lbl.setText(f"Collocation pattern: {coll_cue}  (type the word or phrase)")
            self.coll_hint_lbl.setVisible(True)
        elif coll and stage_mode == "production":
            self.coll_hint_lbl.setText(f"Collocations: {coll}")
            self.coll_hint_lbl.setVisible(True)
        else:
            self.coll_hint_lbl.setVisible(False)
        self.inline_reveal_lbl.setVisible(False)
        self.inline_reveal_lbl.clear()

        self._populate_teach_box(ch)
        if stage_mode == "learn":
            self.stage_stack.setCurrentIndex(0)
            self.start_recall_btn.setText("Got It -> Practice Recall Now")
            self.speak_btn.setVisible(True)
        else:
            self.stage_stack.setCurrentIndex(1)
            self.speak_btn.setVisible(False)
            self.feedback_lbl.setText(
                "Type the word or write an original English sentence with it (Esc disabled)."
                if stage_mode == "production"
                else "No choices — recall and type the English word from context!"
            )

        self.answer_edit.clear()
        self.check_btn.setEnabled(True)
        self.feedback_lbl.setStyleSheet("font-size: 12.5px; color: #cbd5e1; font-weight: 600;")

        self.close_btn.setVisible(self._allow_ahead)
        if self._allow_ahead:
            self.snooze_btn.setText("Finish" if self._continuous else "Close")
            self.snooze_btn.setEnabled(True)
        else:
            self.snooze_btn.setText("Wait 12s...")
            self.snooze_btn.setEnabled(False)
            if os.environ.get("QT_QPA_PLATFORM") != "offscreen":
                self._snooze_unlock_timer.start()

        self.card.adjustSize()
        self.adjustSize()
        screen = QApplication.primaryScreen()
        if screen:
            g = screen.availableGeometry()
            w = max(760, self.width())
            h = max(340, self.height())
            left_pad = max(0, (g.width() - w) // 2)
            top_pad = max(0, int((g.height() - h) * 0.34))
            if is_wayland_session():
                if not self._ls_ready:
                    self._ls_ready = configure_layer_window(
                        self,
                        layer=LAYER_TOP,
                        anchors=ANCHOR_TOP | ANCHOR_LEFT,
                        margins=(left_pad, top_pad, 0, 0),
                        keyboard=KB_ON_DEMAND,
                        exclusive_zone=-1,
                        scope="navox-vocab-gate",
                    )
            else:
                self.move(g.x() + left_pad, g.y() + top_pad)
        self.show()
        self.raise_()
        self.activateWindow()
        if stage_mode == "learn":
            self.start_recall_btn.setFocus()
        else:
            self.answer_edit.setFocus()
        return True

    def _submit_typed(self) -> None:
        guess = self.answer_edit.text().strip()
        if not guess or self._challenge is None:
            return
        self._attempts += 1
        ch = self._challenge

        words = guess.split()
        use_ai_sentence = (
            len(words) >= 3
            and self.apple is not None
            and bool(getattr(self.apple, "api_key", ""))
            and os.environ.get("QT_QPA_PLATFORM") != "offscreen"
        )
        if use_ai_sentence:
            self.check_btn.setEnabled(False)
            self.feedback_lbl.setStyleSheet("font-size: 12.5px; color: #7dd3fc; font-weight: 600;")
            self.feedback_lbl.setText("Checking your sentence context with AI...")

            def _worker() -> None:
                res = self.coach.check_recall_answer(ch, guess, apple_suite=self.apple)
                self._eval_ai_done.emit({"res": res, "guess": guess})

            threading.Thread(target=_worker, daemon=True).start()
            return

        res = self.coach.check_recall_answer(ch, guess, apple_suite=None)
        self._on_eval_done({"res": res, "guess": guess})

    @Slot(dict)
    def _on_eval_done(self, data: dict) -> None:
        self.check_btn.setEnabled(True)
        if self._challenge is None:
            return
        ch = self._challenge
        res = data["res"]
        if res.get("ok"):
            clean_correct = not self._revealed
            rev = self.coach.review_vocab_card(
                ch["card_id"],
                correct=clean_correct,
                attempts=self._attempts,
            )
            nxt = _format_interval(rev["interval_sec"]) if rev else "1 hr"
            self.coach.set_meta("last_gate_ts", str(time.time()))
            self._snooze_unlock_timer.stop()
            self._seen_ids.add(int(ch["card_id"]))
            self._session_done += 1
            payload = rev or {"word": ch["word"]}
            self.solved.emit(payload)
            if self._continuous:
                self.card.flash(QColor(52, 211, 153, 240), 220)
                self.feedback_lbl.setStyleSheet("font-size: 13px; color: #34d399; font-weight: 700;")
                self.feedback_lbl.setText(f"{res.get('feedback', 'Correct!')}  (Next: {nxt})")
                if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
                    self._advance_next_card()
                else:
                    QTimer.singleShot(140, self._advance_next_card)
            else:
                self._challenge = None
                self.hide()
            return

        if res.get("almost"):
            self.card.flash(QColor(251, 191, 36, 230), 380)
            self.feedback_lbl.setStyleSheet("font-size: 12.5px; color: #fbbf24; font-weight: 700;")
        else:
            self.card.flash(QColor(251, 113, 133, 230), 380)
            self._shake_card()
            self.feedback_lbl.setStyleSheet("font-size: 12.5px; color: #fb7185; font-weight: 700;")
        self.feedback_lbl.setText(str(res.get("reason") or f"Hint: {ch['hint']}"))
        self.answer_edit.selectAll()
        self.answer_edit.setFocus()

    def _on_snooze(self) -> None:
        self._snooze_unlock_timer.stop()
        self._batch_timer.stop()
        if self._batch_total_sec > 0 and not self._batch_logged:
            elapsed_sec = max(0, self._batch_total_sec - self._batch_rem_sec)
            if elapsed_sec >= 60:
                self._batch_logged = True
                mins = max(1, elapsed_sec // 60)
                rec = self.coach.record_focus_session(title=self._batch_title, duration_minutes=mins)
                self.batch_finished.emit(
                    {
                        "title": self._batch_title,
                        "minutes": mins,
                        "solved": self._session_done,
                        "streak": rec.get("streak", 0),
                    }
                )
        if not self._allow_ahead:
            self.coach.set_meta("last_gate_ts", str(time.time() - max(0, (self.coach.vocab_interval_minutes() - 10) * 60)))
        self._challenge = None
        self.hide()
        self.snoozed.emit(10)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self._shake_card()
            self.feedback_lbl.setStyleSheet("font-size: 12.5px; color: #fbbf24; font-weight: 700;")
            if self._challenge is not None:
                self.feedback_lbl.setText(f"Esc is disabled — type the word or click 'Reveal / Study'! ({self._challenge['hint']})")
            event.accept()
            return
        super().keyPressEvent(event)

    def hideEvent(self, event) -> None:
        self._snooze_unlock_timer.stop()
        self._batch_timer.stop()
        super().hideEvent(event)
        self.closed.emit()

    def paintEvent(self, _event) -> None:
        # Card surface paints its own cached Aurora border + gradient; keep outer surface empty for 0-lag typing on Wayland.
        return


class VocabStudioPanel(QWidget):
    """Line-by-line (translation-free) Vocabulary Importer, AI Card Builder & Animated Card Inspector."""

    practice_word_requested = Signal(dict)
    _bulk_done = Signal(dict)

    def __init__(
        self,
        coach: FocusCoachEngine,
        apple_suite: Any = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.coach = coach
        self.apple = apple_suite
        self._filter_mode = "all"
        self._cards_cache: list[dict[str, Any]] = []
        self._selected_card: dict[str, Any] | None = None
        self._bulk_done.connect(self._on_bulk_done)
        self._build_ui()
        self.refresh_all()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)

        # Top Vibrant Strip (responsive 2 rows so narrow windows never squish controls)
        top_card = QFrame()
        top_card.setObjectName("vocabTopStrip")
        top_card.setStyleSheet(
            "QFrame#vocabTopStrip { background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 rgba(190,24,93,58), stop:0.5 rgba(109,40,217,58), stop:1 rgba(13,148,136,58)); "
            "border: 1px solid rgba(244, 114, 182, 85); border-radius: 16px; }"
        )
        t_outer = QVBoxLayout(top_card)
        t_outer.setContentsMargins(14, 11, 14, 11)
        t_outer.setSpacing(8)

        t_row1 = QHBoxLayout()
        t_row1.setSpacing(8)
        self.stats_lbl = QLabel("Vocab: 0")
        self.stats_lbl.setWordWrap(True)
        self.stats_lbl.setStyleSheet("font-size: 13px; font-weight: 700; color: #f5d0fe; background: transparent; border: none;")
        t_row1.addWidget(self.stats_lbl, 1)

        self.practice_now_btn = QPushButton("Practice Now")
        self.practice_now_btn.setObjectName("primaryBtn")
        self.practice_now_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.practice_now_btn.clicked.connect(lambda: self.practice_word_requested.emit({"continuous": True, "batch_minutes": 0}))
        t_row1.addWidget(self.practice_now_btn)

        self.ai_vocab_btn = QPushButton("AI +8 IELTS")
        self.ai_vocab_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.ai_vocab_btn.clicked.connect(self._generate_ai_words)
        t_row1.addWidget(self.ai_vocab_btn)
        t_outer.addLayout(t_row1)

        t_row2 = QHBoxLayout()
        t_row2.setSpacing(10)
        self.gate_enable_chk = QCheckBox("Interval pop-up")
        self.gate_enable_chk.setChecked(self.coach.is_vocab_gate_enabled())
        self.gate_enable_chk.setToolTip(
            "Recommended OFF: protects Reading / Algorithms / TryHackMe focus. "
            "Use the timed Batch Sprint sessions below instead."
        )
        self.gate_enable_chk.toggled.connect(self._save_gate_prefs)
        t_row2.addWidget(self.gate_enable_chk)

        self.only_priority_chk = QCheckBox("★ Hard Only")
        self.only_priority_chk.setChecked(self.coach.is_vocab_only_priority())
        self.only_priority_chk.setToolTip("When enabled, practice prioritizes words marked ★ Hard")
        self.only_priority_chk.toggled.connect(self._save_gate_prefs)
        t_row2.addWidget(self.only_priority_chk)

        self.gate_interval_spin = QSpinBox()
        self.gate_interval_spin.setRange(5, 180)
        self.gate_interval_spin.setValue(self.coach.vocab_interval_minutes())
        self.gate_interval_spin.setSuffix("m")
        self.gate_interval_spin.setFixedWidth(74)
        self.gate_interval_spin.setToolTip("Popup interval when interval pop-up is enabled")
        self.gate_interval_spin.valueChanged.connect(self._save_gate_prefs)
        t_row2.addWidget(self.gate_interval_spin)
        t_row2.addStretch(1)
        t_outer.addLayout(t_row2)
        root.addWidget(top_card)

        # ---- Timed Batch Sprint Bar (Deep Focus Protection) ----
        batch_bar = QFrame()
        batch_bar.setObjectName("vocabBatchBar")
        batch_bar.setStyleSheet(
            "QFrame#vocabBatchBar { background: rgba(24, 26, 36, 224); "
            "border: 1px solid rgba(52, 211, 153, 72); border-radius: 13px; }"
        )
        b_outer = QVBoxLayout(batch_bar)
        b_outer.setContentsMargins(14, 9, 14, 9)
        b_outer.setSpacing(6)
        batch_lbl = QLabel("⚡ Batch Sprint (focused vocab block — zero random interruptions):")
        batch_lbl.setWordWrap(True)
        batch_lbl.setStyleSheet("font-size: 12px; font-weight: 700; color: #a7f3d0; border: none; background: transparent;")
        b_outer.addWidget(batch_lbl)

        b_btns_row = QHBoxLayout()
        b_btns_row.setSpacing(8)
        self.sprint_buttons: dict[int, QPushButton] = {}
        for mins in (5, 10, 15, 20):
            sbtn = QPushButton(f"⏱ {mins} min")
            sbtn.setCursor(Qt.CursorShape.PointingHandCursor)
            sbtn.setStyleSheet(
                "QPushButton { background: rgba(16, 185, 129, 36); color: #a7f3d0; "
                "border: 1px solid rgba(52, 211, 153, 105); border-radius: 9px; "
                "padding: 5px 12px; font-size: 12px; font-weight: 800; }"
                "QPushButton:hover { background: rgba(16, 185, 129, 75); color: #ffffff; }"
            )
            sbtn.clicked.connect(
                lambda _c=False, m=mins: self.practice_word_requested.emit({"continuous": True, "batch_minutes": m})
            )
            b_btns_row.addWidget(sbtn)
            self.sprint_buttons[mins] = sbtn
        b_btns_row.addStretch(1)
        b_outer.addLayout(b_btns_row)
        root.addWidget(batch_bar)

        self._cols = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._cols.setSpacing(14)

        # ---- Left: Line-by-Line Importer ----
        imp_card = QFrame()
        imp_card.setProperty("class", "panelCard")
        i_lay = QVBoxLayout(imp_card)
        i_lay.setContentsMargins(16, 16, 16, 16)
        i_lay.setSpacing(10)

        imp_hdr = QLabel("Add Words Line-by-Line (No Translation Needed)")
        imp_hdr.setStyleSheet("font-size: 14.5px; font-weight: 800; color: #f8fafc;")
        i_lay.addWidget(imp_hdr)

        imp_hint = QLabel(
            "Paste English words line by line — AI generates meaning, English definition, "
            "common collocations, IELTS examples & memory hooks."
        )
        imp_hint.setWordWrap(True)
        imp_hint.setStyleSheet("font-size: 12px; color: #cbd5e1; line-height: 1.4;")
        i_lay.addWidget(imp_hint)

        self.bulk_edit = QPlainTextEdit()
        self.bulk_edit.setPlaceholderText(
            "Examples:\n"
            "ubiquitous\n"
            "mitigate\n"
            "take into account\n"
            "exacerbate\n"
            "pragmatic - optional meaning"
        )
        self.bulk_edit.setStyleSheet(
            "QPlainTextEdit { background-color: rgba(14, 16, 24, 236); color: #f4f4f5; "
            "border: 1.5px solid rgba(232, 121, 249, 80); border-radius: 12px; padding: 12px; font-size: 13.5px; }"
            "QPlainTextEdit:focus { border-color: #f472b6; background-color: rgba(20, 22, 32, 246); }"
        )
        self.bulk_edit.setMinimumHeight(140)
        i_lay.addWidget(self.bulk_edit, 1)

        imp_btns = QHBoxLayout()
        imp_btns.setSpacing(8)
        self.import_btn = QPushButton("Add && Enrich with AI")
        self.import_btn.setObjectName("primaryBtn")
        self.import_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.import_btn.clicked.connect(self._import_bulk_lines)

        self.enrich_pending_btn = QPushButton("Enrich Pending")
        self.enrich_pending_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.enrich_pending_btn.clicked.connect(self._enrich_pending)

        imp_btns.addWidget(self.import_btn, 1)
        imp_btns.addWidget(self.enrich_pending_btn)
        i_lay.addLayout(imp_btns)

        self.status_lbl = QLabel("")
        self.status_lbl.setWordWrap(True)
        self.status_lbl.setStyleSheet("font-size: 12px; color: #f0abfc; font-weight: 600;")
        i_lay.addWidget(self.status_lbl)

        self._cols.addWidget(imp_card, 9)

        # ---- Right: Deck + Animated Study Card Preview ----
        deck_card = QFrame()
        deck_card.setProperty("class", "panelCard")
        d_lay = QVBoxLayout(deck_card)
        d_lay.setContentsMargins(16, 16, 16, 16)
        d_lay.setSpacing(10)

        flt_row = QHBoxLayout()
        flt_row.setSpacing(6)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(140)
        self._search_timer.timeout.connect(self.refresh_deck)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search words or meanings...")
        self.search_edit.textChanged.connect(lambda _t: self._search_timer.start())
        flt_row.addWidget(self.search_edit, 1)

        self.flt_all_btn = QPushButton("All")
        self.flt_due_btn = QPushButton("Due")
        self.flt_prio_btn = QPushButton("★ Hard")
        self.flt_master_btn = QPushButton("Mastered")
        for key, btn in (("all", self.flt_all_btn), ("due", self.flt_due_btn), ("priority", self.flt_prio_btn), ("mastered", self.flt_master_btn)):
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFixedHeight(32)
            btn.clicked.connect(lambda _c=False, k=key: self._set_filter(k))
            flt_row.addWidget(btn)
        d_lay.addLayout(flt_row)

        self.vocab_list = QListWidget()
        self.vocab_list.setMinimumHeight(180)
        self.vocab_list.setSpacing(2)
        self.vocab_list.currentRowChanged.connect(self._on_row_selected)
        d_lay.addWidget(self.vocab_list, 5)

        # Elevated Colorful Inspector Card with Scrollable Rich Content
        self.preview_card = QFrame()
        self.preview_card.setObjectName("vocabPreviewCard")
        self.preview_card.setMinimumHeight(180)
        self.preview_card.setStyleSheet(
            "QFrame#vocabPreviewCard { background: qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 rgba(36,24,44,232), stop:1 rgba(22,32,42,232)); "
            "border: 1px solid rgba(244, 114, 182, 85); border-radius: 14px; }"
        )
        p_lay = QVBoxLayout(self.preview_card)
        p_lay.setContentsMargins(14, 12, 14, 12)
        p_lay.setSpacing(8)

        p_hdr = QHBoxLayout()
        p_hdr.setSpacing(8)
        self.prev_word_lbl = QLabel("Select a word")
        self.prev_word_lbl.setStyleSheet("font-size: 18px; font-weight: 800; color: #ffffff; border: none; background: transparent;")
        self.prev_speak_btn = QPushButton("Listen")
        self.prev_speak_btn.setFixedHeight(28)
        self.prev_speak_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.prev_speak_btn.clicked.connect(
            lambda: _speak_word_async(self._selected_card["word"]) if self._selected_card else None
        )
        self.prev_pin_btn = QPushButton("☆ Hard")
        self.prev_pin_btn.setFixedHeight(28)
        self.prev_pin_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.prev_pin_btn.clicked.connect(self._toggle_selected_priority)
        self.prev_practice_btn = QPushButton("Practice")
        self.prev_practice_btn.setObjectName("primaryBtn")
        self.prev_practice_btn.setFixedHeight(28)
        self.prev_practice_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.prev_practice_btn.clicked.connect(
            lambda: self.practice_word_requested.emit({"card": self._selected_card, "continuous": True}) if self._selected_card else None
        )
        self.prev_del_btn = QPushButton("Delete")
        self.prev_del_btn.setFixedHeight(28)
        self.prev_del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.prev_del_btn.clicked.connect(self._delete_selected_word)
        p_hdr.addWidget(self.prev_word_lbl, 1)
        p_hdr.addWidget(self.prev_speak_btn)
        p_hdr.addWidget(self.prev_pin_btn)
        p_hdr.addWidget(self.prev_practice_btn)
        p_hdr.addWidget(self.prev_del_btn)
        p_lay.addLayout(p_hdr)

        prev_scroll = QScrollArea()
        prev_scroll.setWidgetResizable(True)
        prev_scroll.setFrameShape(QFrame.Shape.NoFrame)
        prev_scroll.setStyleSheet("background: transparent; border: none;")
        prev_host = QWidget()
        prev_host.setStyleSheet("background: transparent;")
        ph_lay = QVBoxLayout(prev_host)
        ph_lay.setContentsMargins(0, 0, 4, 0)
        ph_lay.setSpacing(6)

        self.prev_uz_lbl = QLabel("")
        self.prev_uz_lbl.setWordWrap(True)
        self.prev_uz_lbl.setStyleSheet("font-size: 14px; font-weight: 700; color: #7dd3fc; border: none; background: transparent;")
        self.prev_details_lbl = QLabel("")
        self.prev_details_lbl.setWordWrap(True)
        self.prev_details_lbl.setTextFormat(Qt.TextFormat.RichText)
        self.prev_details_lbl.setStyleSheet("font-size: 12.5px; color: #e2e8f0; border: none; background: transparent;")
        ph_lay.addWidget(self.prev_uz_lbl)
        ph_lay.addWidget(self.prev_details_lbl)
        ph_lay.addStretch(1)
        prev_scroll.setWidget(prev_host)
        p_lay.addWidget(prev_scroll, 1)

        d_lay.addWidget(self.preview_card, 4)
        self._cols.addWidget(deck_card, 11)
        root.addLayout(self._cols, 1)

    def _update_responsive_layout(self) -> None:
        win = self.window()
        avail = min(self.width(), win.width() - 210) if win and win.width() > 0 else self.width()
        want = QBoxLayout.Direction.TopToBottom if (self.width() < 740 or avail < 740) else QBoxLayout.Direction.LeftToRight
        if self._cols.direction() != want:
            self._cols.setDirection(want)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._update_responsive_layout()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_responsive_layout()

    def refresh_all(self) -> None:
        st = self.coach.vocab_stats()
        self.stats_lbl.setText(
            f"Total: {st['total']}  •  Due: {st['due']}  •  ★ Hard: {st.get('priority', 0)}  •  Mastered: {st['mastered']}"
        )
        self.refresh_deck()

    def _set_filter(self, mode: str) -> None:
        self._filter_mode = mode
        self.refresh_deck()

    def refresh_deck(self) -> None:
        for key, btn in (("all", self.flt_all_btn), ("due", self.flt_due_btn), ("priority", self.flt_prio_btn), ("mastered", self.flt_master_btn)):
            btn.setObjectName("primaryBtn" if self._filter_mode == key else "")
            btn.style().unpolish(btn)
            btn.style().polish(btn)

        q = self.search_edit.text().strip()
        cards = self.coach.list_vocab_cards(search=q, limit=250)
        if self._filter_mode == "due":
            cards = [c for c in cards if c["due"]]
        elif self._filter_mode == "priority":
            cards = [c for c in cards if int(c.get("priority") or 0) > 0]
        elif self._filter_mode == "mastered":
            cards = [c for c in cards if int(c["repetitions"]) >= 3]
        self._cards_cache = cards

        self.vocab_list.clear()
        for card in cards:
            is_p = int(card.get("priority") or 0) > 0
            tag = "★ HARD" if is_p else ("DUE" if card["due"] else (f"✓ M{card['repetitions']}" if card["repetitions"] >= 3 else f"M{card['repetitions']}"))
            pos = f" ({card['part_of_speech']})" if card.get("part_of_speech") else ""
            item = QListWidgetItem(f"[{tag}]  {card['word']}{pos}  —  {card['uzbek']}")
            if is_p:
                item.setForeground(QColor("#fde047"))
            elif card["due"]:
                item.setForeground(QColor("#f9a8d4"))
            elif int(card["repetitions"]) >= 3:
                item.setForeground(QColor("#6ee7b7"))
            else:
                item.setForeground(QColor("#bae6fd"))
            self.vocab_list.addItem(item)

        if cards:
            self.vocab_list.setCurrentRow(0)
        else:
            self._selected_card = None
            self.prev_word_lbl.setText("Deck is empty")
            self.prev_uz_lbl.setText("Add your own words line by line on the left")
            self.prev_details_lbl.setText(
                "<p style='color:#cbd5e1;'>Even without translations, AI automatically adds "
                "<b style='color:#7dd3fc;'>General American (US) pronunciation</b>, meaning, collocations & examples.</p>"
            )

    def _on_row_selected(self, row: int) -> None:
        if row < 0 or row >= len(self._cards_cache):
            return
        card = self._cards_cache[row]
        self._selected_card = card
        self.prev_pin_btn.setText("★ Hard" if int(card.get("priority") or 0) > 0 else "☆ Hard")
        pos = f"  <span style='color:#f0abfc;font-size:12px;'>[{escape(str(card['part_of_speech']))}]</span>" if card.get("part_of_speech") else ""
        self.prev_word_lbl.setText(f"{escape(card['word'])}{pos}")
        self.prev_uz_lbl.setText(card["uzbek"])

        blocks: list[str] = []
        if card.get("pronunciation"):
            blocks.append(f"<p style='margin:2px 0;'><b style='color:#38bdf8;'>US Pronunciation:</b> <span style='color:#e0f2fe;'>{escape(card['pronunciation'])}</span></p>")
        if card.get("meaning_en"):
            blocks.append(f"<p style='margin:2px 0;'><b style='color:#93c5fd;'>Definition:</b> {escape(card['meaning_en'])}</p>")
        if card.get("collocations"):
            blocks.append(f"<p style='margin:2px 0;'><b style='color:#6ee7b7;'>Collocations:</b> {escape(card['collocations'])}</p>")
        if card.get("example"):
            blocks.append(f"<p style='margin:4px 0; color:#ffffff;'><b style='color:#c4b5fd;'>Example:</b> {escape(card['example'])}</p>")
        if card.get("mnemonic"):
            blocks.append(f"<p style='margin:2px 0; color:#fde68a;'><b>Memory Hook:</b> {escape(card['mnemonic'])}</p>")
        if card.get("last_user_sentence"):
            blocks.append(f"<p style='margin:2px 0; color:#a5f3fc;'><b>Your Sentence:</b> {escape(card['last_user_sentence'])}</p>")
        blocks.append(
            f"<p style='margin:6px 0 0 0; color:#94a3b8; font-size:11.5px;'>"
            f"Correct: <b style='color:#34d399;'>{card['correct_count']}</b>  •  "
            f"Wrong: <b style='color:#fb7185;'>{card['wrong_count']}</b>  •  "
            f"Level: <b style='color:#c084fc;'>M{card['repetitions']}</b></p>"
        )
        self.prev_details_lbl.setText("".join(blocks))
        _animate_fade(self.prev_word_lbl, duration_ms=190, start_opacity=0.25)
        _animate_fade(self.prev_details_lbl, duration_ms=240, start_opacity=0.15)

    def _toggle_selected_priority(self) -> None:
        if not self._selected_card:
            return
        cid = int(self._selected_card["id"])
        new_p = 0 if int(self._selected_card.get("priority") or 0) > 0 else 1
        self.coach.set_vocab_priority(cid, new_p)
        self.status_lbl.setText(
            f"★ '{self._selected_card['word']}' marked as Hard." if new_p > 0 else f"'{self._selected_card['word']}' returned to normal queue."
        )
        self.refresh_all()

    def _delete_selected_word(self) -> None:
        if not self._selected_card:
            return
        self.coach.delete_vocab_card(int(self._selected_card["id"]))
        self.status_lbl.setText(f"Deleted: {self._selected_card['word']}")
        self.refresh_all()

    def _save_gate_prefs(self) -> None:
        self.coach.set_vocab_gate_enabled(self.gate_enable_chk.isChecked())
        self.coach.set_vocab_only_priority(self.only_priority_chk.isChecked())
        self.coach.set_vocab_interval_minutes(int(self.gate_interval_spin.value()))

    def _import_bulk_lines(self) -> None:
        raw = self.bulk_edit.toPlainText().strip()
        if not raw:
            self.status_lbl.setText("Enter at least one word first.")
            return
        self.import_btn.setEnabled(False)
        self.status_lbl.setText("Analyzing words and generating AI definitions & examples...")

        def _worker() -> None:
            try:
                res = self.coach.import_vocab_lines(raw, apple_suite=self.apple, topic="My Deck")
                res["mode"] = "import"
            except Exception as exc:
                res = {"ok": False, "mode": "import", "error": str(exc)}
            self._bulk_done.emit(res)

        threading.Thread(target=_worker, daemon=True).start()

    def _enrich_pending(self) -> None:
        if self.apple is None:
            self.status_lbl.setText("AI engine is not configured.")
            return
        self.enrich_pending_btn.setEnabled(False)
        self.status_lbl.setText("Enriching pending words with AI translations & examples...")

        def _worker() -> None:
            try:
                res = self.coach.enrich_pending_vocab(self.apple, limit=25)
                res["mode"] = "enrich"
            except Exception as exc:
                res = {"ok": False, "mode": "enrich", "error": str(exc)}
            self._bulk_done.emit(res)

        threading.Thread(target=_worker, daemon=True).start()

    def _generate_ai_words(self) -> None:
        if self.apple is None:
            self.status_lbl.setText("AI engine is not configured.")
            return
        self.ai_vocab_btn.setEnabled(False)
        self.status_lbl.setText("Generating 8 new IELTS Band 8 vocabulary cards...")

        def _worker() -> None:
            try:
                res = self.coach.generate_ai_vocab_batch(self.apple, topic="IELTS Academic & Tech", count=8)
                res["mode"] = "batch"
            except Exception as exc:
                res = {"ok": False, "mode": "batch", "error": str(exc)}
            self._bulk_done.emit(res)

        threading.Thread(target=_worker, daemon=True).start()

    @Slot(dict)
    def _on_bulk_done(self, res: dict) -> None:
        self.import_btn.setEnabled(True)
        self.enrich_pending_btn.setEnabled(True)
        self.ai_vocab_btn.setEnabled(True)
        mode = res.get("mode", "")
        if not res.get("ok"):
            self.status_lbl.setText(f"⚠ {res.get('error', 'An error occurred')}")
            return
        if mode == "import":
            self.bulk_edit.clear()
            ai_n = int(res.get("ai_enriched") or 0)
            tot_n = int(res.get("added") or 0)
            pend = int(res.get("pending_enrichment") or 0)
            msg = f"✓ Added {tot_n} word(s) ({ai_n} enriched by AI)."
            if pend > 0:
                msg += f" {pend} pending enrichment."
            self.status_lbl.setText(msg)
        elif mode == "enrich":
            cnt = int(res.get("count") or 0)
            self.status_lbl.setText(str(res.get("message") or f"✓ Enriched {cnt} word(s) with AI!"))
        else:
            self.status_lbl.setText(f"✓ Added {res.get('added', 0)} new IELTS words!")
        _animate_fade(self.status_lbl, duration_ms=260, start_opacity=0.1)
        self.refresh_all()


class _PlanItemEditDialog(QDialog):
    """Compact PRO modal dialog for editing an existing Focus Calendar block."""

    def __init__(self, item: dict[str, Any], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Edit Focus Block")
        self.setMinimumWidth(400)
        lay = QVBoxLayout(self)
        form = QFormLayout()
        form.setSpacing(10)
        self.title_edit = QLineEdit(str(item.get("title") or ""))
        self.time_edit = QLineEdit(str(item.get("time_slot") or "18:00"))
        self.min_spin = QSpinBox()
        self.min_spin.setRange(5, 240)
        self.min_spin.setSuffix(" min")
        self.min_spin.setValue(int(item.get("duration_minutes") or 15))
        self.url_edit = QLineEdit(str(item.get("launch_target") or ""))
        form.addRow("Title:", self.title_edit)
        form.addRow("Time (HH:MM):", self.time_edit)
        form.addRow("Duration:", self.min_spin)
        form.addRow("URL / Target:", self.url_edit)
        lay.addLayout(form)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)


class FocusCalendarPanel(QWidget):
    """Pro Apple-style Colorful Smart Focus Calendar with Weekly Rhythm, Goal Animation & Habit Tracker."""

    start_focus_requested = Signal(dict)
    practice_vocab_requested = Signal()
    open_pomodoro_requested = Signal()

    def __init__(
        self,
        coach: FocusCoachEngine,
        apple_suite: Any = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.coach = coach
        self.apple = apple_suite
        self._selected_date = date.today().isoformat()
        self._cal_year = date.today().year
        self._cal_month = date.today().month
        self._day_cells: list[QPushButton] = []
        self._week_btns: list[QPushButton] = []
        self._build_ui()
        self.refresh_all()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)

        # Top Vibrant Gradient KPI Cards (responsive 1x4 wide / 2x2 narrow)
        self._kpi_grid = QGridLayout()
        self._kpi_grid.setSpacing(10)
        self.kpi_streak = self._make_kpi_card("Focus Streak", "0 days", "#fbbf24", "rgba(180,83,9,68)", "rgba(251,191,36,115)")
        self.kpi_minutes = self._make_kpi_card("Today's Focus", "0 / 60m", "#38bdf8", "rgba(14,116,144,68)", "rgba(56,189,248,115)")
        self.kpi_tasks = self._make_kpi_card("Completed", "0 / 3", "#34d399", "rgba(4,120,87,68)", "rgba(52,211,153,115)")
        self.kpi_vocab = self._make_kpi_card("IELTS Vocab", "0 / 0", "#f0abfc", "rgba(134,25,143,68)", "rgba(232,121,249,115)")
        self._kpi_cards = (self.kpi_streak, self.kpi_minutes, self.kpi_tasks, self.kpi_vocab)
        for i, card in enumerate(self._kpi_cards):
            self._kpi_grid.addWidget(card, 0, i)
        self._kpi_two_row = False
        root.addLayout(self._kpi_grid)

        # Daily Goal + 7-Day Weekly Rhythm Bar
        rhythm_card = QFrame()
        rhythm_card.setProperty("class", "panelCard")
        rhy_lay = QVBoxLayout(rhythm_card)
        rhy_lay.setContentsMargins(16, 12, 16, 12)
        rhy_lay.setSpacing(9)

        goal_hdr = QHBoxLayout()
        goal_hdr.setSpacing(8)
        self.goal_lbl = QLabel("Today's Goal: 0 / 60 min (0%)")
        self.goal_lbl.setStyleSheet("font-size: 12.5px; font-weight: 700; color: #f5d0fe;")
        goal_hdr.addWidget(self.goal_lbl, 1)

        g_t = QLabel("Daily goal:")
        g_t.setStyleSheet("font-size: 11.5px; color: #a1a1aa;")
        self.goal_spin = QSpinBox()
        self.goal_spin.setRange(15, 480)
        self.goal_spin.setSingleStep(15)
        self.goal_spin.setSuffix("m")
        self.goal_spin.setFixedWidth(84)
        self.goal_spin.setValue(self.coach.daily_goal_minutes())
        self.goal_spin.valueChanged.connect(self._on_goal_changed)
        goal_hdr.addWidget(g_t)
        goal_hdr.addWidget(self.goal_spin)
        rhy_lay.addLayout(goal_hdr)

        self.goal_bar = QProgressBar()
        self.goal_bar.setFixedHeight(8)
        self.goal_bar.setTextVisible(False)
        self.goal_bar.setStyleSheet(
            "QProgressBar { background: rgba(255,255,255,18); border: none; border-radius: 4px; }"
            "QProgressBar::chunk { background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #f43f5e, stop:0.5 #a855f7, stop:1 #10b981); border-radius: 4px; }"
        )
        rhy_lay.addWidget(self.goal_bar)

        self.week_row = QHBoxLayout()
        self.week_row.setSpacing(7)
        rhy_lay.addLayout(self.week_row)
        root.addWidget(rhythm_card)

        self._cols = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._cols.setSpacing(14)

        # ---- Left Column: Planner ----
        left_card = QFrame()
        left_card.setProperty("class", "panelCard")
        l_lay = QVBoxLayout(left_card)
        l_lay.setContentsMargins(16, 14, 16, 14)
        l_lay.setSpacing(10)

        day_hdr = QHBoxLayout()
        day_hdr.setSpacing(7)
        self.btn_today = QPushButton("Today")
        self.btn_tomorrow = QPushButton("Tomorrow")
        self.btn_tomorrow_auto = QPushButton("Plan Tomorrow")
        self.btn_pomodoro = QPushButton("🍅 Pomodoro")
        self.btn_pomodoro.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_pomodoro.setFixedHeight(31)
        self.btn_pomodoro.setToolTip("Open floating Pomodoro timer widget on screen")
        self.btn_pomodoro.setStyleSheet(
            "QPushButton { background: rgba(244, 63, 94, 42); color: #fecdd3; border: 1px solid rgba(251, 113, 133, 110); "
            "border-radius: 9px; padding: 0 11px; font-weight: 700; }"
            "QPushButton:hover { background: rgba(244, 63, 94, 95); color: #ffffff; }"
        )
        self.btn_pomodoro.clicked.connect(self.open_pomodoro_requested.emit)
        for b in (self.btn_today, self.btn_tomorrow, self.btn_tomorrow_auto):
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFixedHeight(31)
        self.btn_today.clicked.connect(lambda: self._select_date(date.today().isoformat()))
        self.btn_tomorrow.clicked.connect(lambda: self._select_date((date.today() + timedelta(days=1)).isoformat()))
        self.btn_tomorrow_auto.clicked.connect(self._auto_plan_tomorrow)
        day_hdr.addWidget(self.btn_today)
        day_hdr.addWidget(self.btn_tomorrow)
        day_hdr.addStretch(1)
        day_hdr.addWidget(self.btn_pomodoro)
        day_hdr.addWidget(self.btn_tomorrow_auto)
        l_lay.addLayout(day_hdr)

        quick_row = QHBoxLayout()
        quick_row.setSpacing(7)
        for label, mins, url, clr in (
            ("TypingClub 15m", 15, "https://www.typingclub.com", "rgba(56,189,248,55)"),
            ("TryHackMe 20m", 20, "https://tryhackme.com", "rgba(16,185,129,55)"),
            ("IELTS Vocab", 10, "vocab_gate", "rgba(168,85,247,55)"),
        ):
            qb = QPushButton(f"▶ {label}")
            qb.setCursor(Qt.CursorShape.PointingHandCursor)
            qb.setFixedHeight(28)
            qb.setStyleSheet(
                f"QPushButton {{ background: {clr}; color: #ffffff; "
                "border: 1px solid rgba(255,255,255,60); border-radius: 9px; font-size: 11.5px; padding: 0 11px; font-weight: 700; }"
                "QPushButton:hover { border-color: #ffffff; }"
            )
            if url == "vocab_gate":
                qb.clicked.connect(self.practice_vocab_requested.emit)
            else:
                qb.clicked.connect(
                    lambda _c=False, t=label.split()[0], m=mins, u=url: self.start_focus_requested.emit(
                        {"title": t, "duration_minutes": m, "launch_target": u}
                    )
                )
            quick_row.addWidget(qb)
        quick_row.addStretch(1)
        l_lay.addLayout(quick_row)

        self.plan_date_lbl = QLabel("")
        self.plan_date_lbl.setStyleSheet("font-size: 13px; font-weight: 800; color: #f0abfc;")
        l_lay.addWidget(self.plan_date_lbl)

        self.plan_scroll = QScrollArea()
        self.plan_scroll.setWidgetResizable(True)
        self.plan_scroll.setMinimumHeight(210)
        self.plan_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.plan_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.plan_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self.plan_host = QWidget()
        self.plan_host.setStyleSheet("background: transparent;")
        self.plan_list_lay = QVBoxLayout(self.plan_host)
        self.plan_list_lay.setContentsMargins(0, 0, 6, 0)
        self.plan_list_lay.setSpacing(6)
        self.plan_list_lay.addStretch(1)
        self.plan_scroll.setWidget(self.plan_host)
        l_lay.addWidget(self.plan_scroll, 1)

        add_box = QFrame()
        add_box.setObjectName("focusAddBox")
        add_box.setStyleSheet(
            "QFrame#focusAddBox { background: rgba(18, 20, 30, 248); border: 1px solid rgba(255, 255, 255, 34); border-radius: 12px; }"
        )
        ab_lay = QVBoxLayout(add_box)
        ab_lay.setContentsMargins(12, 10, 12, 10)
        ab_lay.setSpacing(7)

        row1 = QHBoxLayout()
        row1.setSpacing(7)
        self.new_time_edit = QLineEdit("20:00")
        self.new_time_edit.setFixedWidth(64)
        self.new_time_edit.setPlaceholderText("HH:MM")
        self.new_title_edit = QLineEdit()
        self.new_title_edit.setPlaceholderText("New task or habit...")
        self.new_min_spin = QSpinBox()
        self.new_min_spin.setRange(5, 180)
        self.new_min_spin.setValue(15)
        self.new_min_spin.setSuffix("m")
        self.new_min_spin.setFixedWidth(82)
        row1.addWidget(self.new_time_edit)
        row1.addWidget(self.new_title_edit, 1)
        row1.addWidget(self.new_min_spin)
        ab_lay.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(7)
        self.new_url_edit = QLineEdit()
        self.new_url_edit.setPlaceholderText("Optional URL (e.g. https://tryhackme.com)")
        self.new_habit_chk = QCheckBox("Daily")
        self.add_task_btn = QPushButton("+ Add")
        self.add_task_btn.setObjectName("primaryBtn")
        self.add_task_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.add_task_btn.setFixedHeight(32)
        self.add_task_btn.clicked.connect(self._add_plan_or_habit)
        row2.addWidget(self.new_url_edit, 1)
        row2.addWidget(self.new_habit_chk)
        row2.addWidget(self.add_task_btn)
        ab_lay.addLayout(row2)
        l_lay.addWidget(add_box)

        self._cols.addWidget(left_card, 11)

        # ---- Right Column: Monthly Heatmap Calendar + Habit Manager ----
        right_col = QVBoxLayout()
        right_col.setSpacing(12)

        cal_card = QFrame()
        cal_card.setProperty("class", "panelCard")
        cal_lay = QVBoxLayout(cal_card)
        cal_lay.setContentsMargins(16, 14, 16, 14)
        cal_lay.setSpacing(8)

        cal_hdr = QHBoxLayout()
        self.cal_prev_btn = QPushButton("‹")
        self.cal_next_btn = QPushButton("›")
        for b in (self.cal_prev_btn, self.cal_next_btn):
            b.setFixedSize(30, 30)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setStyleSheet(
                "QPushButton { background: rgba(34,48,82,220); color: #ffffff; border: 1px solid rgba(125,211,252,75); "
                "border-radius: 9px; padding: 0px; font-size: 16px; font-weight: 700; }"
                "QPushButton:hover { border-color: #38bdf8; background: rgba(56,189,248,60); }"
            )
        self.cal_prev_btn.clicked.connect(lambda: self._shift_month(-1))
        self.cal_next_btn.clicked.connect(lambda: self._shift_month(1))
        self.cal_title_lbl = QLabel("")
        self.cal_title_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.cal_title_lbl.setStyleSheet("font-size: 13.5px; font-weight: 800; color: #f8fafc;")
        cal_hdr.addWidget(self.cal_prev_btn)
        cal_hdr.addWidget(self.cal_title_lbl, 1)
        cal_hdr.addWidget(self.cal_next_btn)
        cal_lay.addLayout(cal_hdr)

        self.cal_grid = QGridLayout()
        self.cal_grid.setSpacing(5)
        for col_i, wname in enumerate(("Mo", "Tu", "We", "Th", "Fr", "Sa", "Su")):
            wl = QLabel(wname)
            wl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            wl.setStyleSheet("font-size: 11px; font-weight: 700; color: #94a3b8;")
            self.cal_grid.addWidget(wl, 0, col_i)
        cal_lay.addLayout(self.cal_grid)
        right_col.addWidget(cal_card)

        hab_card = QFrame()
        hab_card.setProperty("class", "panelCard")
        h_lay = QVBoxLayout(hab_card)
        h_lay.setContentsMargins(16, 12, 16, 12)
        h_lay.setSpacing(8)

        h_hdr = QHBoxLayout()
        h_title = QLabel("Recurring Daily Habits")
        h_title.setStyleSheet("font-size: 13px; font-weight: 700; color: #a7f3d0;")
        self.del_habit_btn = QPushButton("Delete")
        self.del_habit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.del_habit_btn.setFixedHeight(26)
        self.del_habit_btn.setStyleSheet(
            "QPushButton { background: rgba(244,63,94,34); color: #fda4af; border: 1px solid rgba(251,113,133,85); "
            "border-radius: 8px; padding: 0 10px; font-size: 11.5px; font-weight: 700; }"
            "QPushButton:hover { background: rgba(244,63,94,65); color: #ffffff; }"
        )
        self.del_habit_btn.clicked.connect(self._delete_selected_habit)
        h_hdr.addWidget(h_title, 1)
        h_hdr.addWidget(self.del_habit_btn)
        h_lay.addLayout(h_hdr)

        self.habits_list = QListWidget()
        self.habits_list.setMinimumHeight(105)
        self.habits_list.setSpacing(3)
        h_lay.addWidget(self.habits_list, 1)

        right_col.addWidget(hab_card, 1)
        self._cols.addLayout(right_col, 9)
        root.addLayout(self._cols, 1)

    def _update_responsive_layout(self) -> None:
        win = self.window()
        avail = min(self.width(), win.width() - 210) if win and win.width() > 0 else self.width()
        w = min(self.width(), avail) if avail > 0 else self.width()
        want_dir = QBoxLayout.Direction.TopToBottom if w < 740 else QBoxLayout.Direction.LeftToRight
        if self._cols.direction() != want_dir:
            self._cols.setDirection(want_dir)
        want_two_row = w < 640
        if want_two_row != self._kpi_two_row:
            self._kpi_two_row = want_two_row
            for card in self._kpi_cards:
                self._kpi_grid.removeWidget(card)
            for idx, card in enumerate(self._kpi_cards):
                r, c = (idx // 2, idx % 2) if want_two_row else (0, idx)
                self._kpi_grid.addWidget(card, r, c)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._update_responsive_layout()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_responsive_layout()

    @staticmethod
    def _make_kpi_card(title: str, value: str, accent: str, bg_rgba: str, border_rgba: str) -> QFrame:
        card = QFrame()
        card.setObjectName("kpiCard")
        card.setStyleSheet(
            f"QFrame#kpiCard {{ background: qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 {bg_rgba}, stop:1 rgba(24,33,58,210)); "
            f"border: 1.5px solid {border_rgba}; border-radius: 15px; }}"
        )
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 11, 14, 11)
        lay.setSpacing(3)
        t_lbl = QLabel(title.upper())
        t_lbl.setStyleSheet("font-size: 10px; font-weight: 800; letter-spacing: 1px; color: #e2e8f0; background: transparent; border: none;")
        v_lbl = QLabel(value)
        v_lbl.setObjectName("kpiValue")
        v_lbl.setStyleSheet(f"font-size: 16.5px; font-weight: 800; color: {accent}; background: transparent; border: none;")
        lay.addWidget(t_lbl)
        lay.addWidget(v_lbl)
        return card

    @staticmethod
    def _set_kpi_value(card: QFrame, val: str) -> None:
        lbl = card.findChild(QLabel, "kpiValue")
        if lbl is not None and lbl.text() != val:
            lbl.setText(val)
            _animate_fade(lbl, duration_ms=220, start_opacity=0.25)

    def refresh_all(self) -> None:
        self._refresh_kpis()
        self._refresh_week_rhythm()
        self._refresh_plan_list()
        self._refresh_calendar()
        self._refresh_habits_list()

    def _on_goal_changed(self, mins: int) -> None:
        self.coach.set_daily_goal_minutes(mins)
        self._refresh_kpis()
        self._refresh_week_rhythm()

    def _refresh_kpis(self) -> None:
        s = self.coach.today_summary()
        vs = self.coach.vocab_stats()
        goal = self.coach.daily_goal_minutes()
        done_m = int(s["done_minutes"])
        pct = min(100, int(round((done_m / float(max(1, goal))) * 100)))
        self.goal_lbl.setText(f"Today's Goal: {done_m} / {goal} min ({pct}%)")
        self.goal_bar.setRange(0, max(1, goal))
        target_v = min(goal, done_m)
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            self.goal_bar.setValue(target_v)
        else:
            anim = QPropertyAnimation(self.goal_bar, b"value", self.goal_bar)
            anim.setDuration(320)
            anim.setStartValue(self.goal_bar.value())
            anim.setEndValue(target_v)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            self._bar_anim = anim
            anim.start()

        self._set_kpi_value(self.kpi_streak, f"{s['overall_streak']} days")
        self._set_kpi_value(self.kpi_minutes, f"{done_m} / {max(goal, s['planned_minutes'])}m")
        self._set_kpi_value(self.kpi_tasks, f"{s['done_tasks']} / {s['total_tasks']}")
        self._set_kpi_value(self.kpi_vocab, f"{vs['mastered']} / {vs['total']} (Due {vs['due']})")

    def _refresh_week_rhythm(self) -> None:
        for b in self._week_btns:
            self.week_row.removeWidget(b)
            b.hide()
            b.setParent(None)
            b.deleteLater()
        self._week_btns.clear()

        week = self.coach.get_week_overview(self._selected_date)
        for day_info in week:
            ds = day_info["date"]
            mins = int(day_info["minutes"])
            label = f"{day_info['weekday']} {day_info['day']}\n{mins}m"
            btn = QPushButton(label)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFixedHeight(42)
            selected = ds == self._selected_date
            ratio = float(day_info["ratio"])
            if ratio >= 0.85:
                bg = "rgba(16, 185, 129, 95)"
            elif mins > 0:
                bg = "rgba(56, 189, 248, 70)"
            else:
                bg = "rgba(255, 255, 255, 16)"
            border = "2px solid #e879f9" if selected else ("1.5px solid #38bdf8" if day_info["is_today"] else "1px solid rgba(148,163,184,48)")
            btn.setStyleSheet(
                f"QPushButton {{ background: {bg}; color: #ffffff; border: {border}; "
                "border-radius: 10px; font-size: 11px; font-weight: 700; padding: 3px 4px; }"
                "QPushButton:hover { border-color: #7dd3fc; }"
            )
            btn.clicked.connect(lambda _c=False, d_iso=ds: self._select_date(d_iso))
            self.week_row.addWidget(btn, 1)
            self._week_btns.append(btn)

    def _select_date(self, date_iso: str) -> None:
        self._selected_date = date_iso
        try:
            d = date.fromisoformat(date_iso)
            self._cal_year = d.year
            self._cal_month = d.month
        except Exception:
            pass
        self.coach.ensure_day_plan(self._selected_date)
        self._refresh_week_rhythm()
        self._refresh_plan_list()
        self._refresh_calendar()

    def _refresh_plan_list(self) -> None:
        today_iso = date.today().isoformat()
        tmrw_iso = (date.today() + timedelta(days=1)).isoformat()
        self.btn_today.setObjectName("primaryBtn" if self._selected_date == today_iso else "")
        self.btn_tomorrow.setObjectName("primaryBtn" if self._selected_date == tmrw_iso else "")
        for b in (self.btn_today, self.btn_tomorrow):
            b.style().unpolish(b)
            b.style().polish(b)

        tag = "Today" if self._selected_date == today_iso else ("Tomorrow" if self._selected_date == tmrw_iso else self._selected_date)
        self.plan_date_lbl.setText(f"Daily Schedule — {tag} ({self._selected_date})")
        _animate_fade(self.plan_date_lbl, duration_ms=190, start_opacity=0.25)

        while self.plan_list_lay.count() > 1:
            it = self.plan_list_lay.takeAt(0)
            w = it.widget() if it else None
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        items = self.coach.ensure_day_plan(self._selected_date)
        for item in items:
            row_card = QFrame()
            row_card.setObjectName("planRowCard")
            row_card.setMinimumHeight(58)
            row_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            done = bool(item["done"])
            accent = item["accent"] or "#38bdf8"
            row_card.setStyleSheet(
                f"QFrame#planRowCard {{ background: {'rgba(16, 185, 129, 34)' if done else 'rgba(30, 32, 46, 224)'}; "
                f"border: 1.5px solid {'rgba(52, 211, 153, 115)' if done else 'rgba(255, 255, 255, 28)'}; "
                "border-radius: 12px; }"
            )
            r_lay = QHBoxLayout(row_card)
            r_lay.setContentsMargins(10, 6, 10, 6)
            r_lay.setSpacing(9)

            chk = QCheckBox()
            chk.setChecked(done)
            chk.toggled.connect(lambda _c, iid=item["id"]: self._toggle_item_done(iid))
            r_lay.addWidget(chk)

            t_pill = QLabel(item["time_slot"])
            t_pill.setStyleSheet(
                f"background: rgba(255,255,255,20); color: {accent}; border-radius: 8px; "
                "padding: 3px 9px; font-size: 11.5px; font-weight: 700;"
            )
            r_lay.addWidget(t_pill)

            title_col = QVBoxLayout()
            title_col.setSpacing(2)
            name_lbl = QLabel(item["title"])
            name_lbl.setWordWrap(True)
            name_lbl.setStyleSheet(
                f"font-size: 13.5px; font-weight: 700; color: {'#94a3b8' if done else '#ffffff'}; "
                f"{'text-decoration: line-through;' if done else ''} border: none; background: transparent;"
            )
            sub_txt = f"{item['completed_minutes']}/{item['duration_minutes']} min"
            if item["streak"] > 0:
                sub_txt += f"  •  Streak {item['streak']}d"
            sub_lbl = QLabel(sub_txt)
            sub_lbl.setStyleSheet("font-size: 11px; color: #cbd5e1; border: none; background: transparent;")
            title_col.addWidget(name_lbl)
            title_col.addWidget(sub_lbl)
            r_lay.addLayout(title_col, 1)

            start_btn = QPushButton(f"Start {item['duration_minutes']}m")
            start_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            start_btn.setFixedHeight(30)
            start_btn.setStyleSheet(
                f"QPushButton {{ background: rgba(56, 189, 248, 55); color: #ffffff; "
                f"border: 1px solid {accent}; border-radius: 9px; padding: 0 12px; font-size: 12px; font-weight: 700; }}"
                "QPushButton:hover { background: rgba(56, 189, 248, 115); }"
            )
            start_btn.clicked.connect(lambda _c=False, it=item: self.start_focus_requested.emit(it))
            r_lay.addWidget(start_btn)

            edit_btn = QPushButton("✎")
            edit_btn.setFixedSize(28, 28)
            edit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            edit_btn.setStyleSheet(
                "QPushButton { background: transparent; color: #cbd5e1; border: none; border-radius: 7px; padding: 0px; font-size: 14px; }"
                "QPushButton:hover { color: #7dd3fc; background: rgba(56,189,248,35); }"
            )
            edit_btn.clicked.connect(lambda _c=False, it=item: self._edit_plan_item(it))
            r_lay.addWidget(edit_btn)

            del_btn = QPushButton("×")
            del_btn.setFixedSize(28, 28)
            del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            del_btn.setStyleSheet(
                "QPushButton { background: transparent; color: #94a3b8; border: none; border-radius: 7px; padding: 0px; font-size: 16px; }"
                "QPushButton:hover { color: #fb7185; background: rgba(244,63,94,35); }"
            )
            del_btn.clicked.connect(lambda _c=False, iid=item["id"]: self._delete_plan_item(iid))
            r_lay.addWidget(del_btn)

            self.plan_list_lay.insertWidget(self.plan_list_lay.count() - 1, row_card)
        self.plan_host.adjustSize()

    def _toggle_item_done(self, item_id: int) -> None:
        self.coach.toggle_plan_done(item_id)
        self.refresh_all()

    def _edit_plan_item(self, item: dict[str, Any]) -> None:
        dlg = _PlanItemEditDialog(item, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.coach.update_plan_item(
                int(item["id"]),
                title=dlg.title_edit.text(),
                duration_minutes=int(dlg.min_spin.value()),
                time_slot=dlg.time_edit.text(),
                launch_target=dlg.url_edit.text(),
            )
            self.refresh_all()

    def _delete_plan_item(self, item_id: int) -> None:
        self.coach.delete_plan_item(item_id)
        self.refresh_all()

    def _add_plan_or_habit(self) -> None:
        title = self.new_title_edit.text().strip()
        if not title:
            return
        mins = int(self.new_min_spin.value())
        tm = self.new_time_edit.text().strip() or "18:00"
        url = self.new_url_edit.text().strip()
        if self.new_habit_chk.isChecked():
            self.coach.add_habit(title=title, target_minutes=mins, launch_target=url, planned_time=tm)
            self.coach.ensure_day_plan(self._selected_date)
        else:
            self.coach.add_plan_item(self._selected_date, title=title, duration_minutes=mins, time_slot=tm, launch_target=url)
        self.new_title_edit.clear()
        self.new_url_edit.clear()
        self.new_habit_chk.setChecked(False)
        self.refresh_all()

    def _auto_plan_tomorrow(self) -> None:
        tmrw = (date.today() + timedelta(days=1)).isoformat()
        self.coach.plan_tomorrow(carry_unfinished=True)
        self._select_date(tmrw)

    def _shift_month(self, delta: int) -> None:
        m = self._cal_month + delta
        y = self._cal_year
        if m < 1:
            m = 12
            y -= 1
        elif m > 12:
            m = 1
            y += 1
        self._cal_year, self._cal_month = y, m
        self._refresh_calendar()

    def _refresh_calendar(self) -> None:
        for b in self._day_cells:
            self.cal_grid.removeWidget(b)
            b.hide()
            b.setParent(None)
            b.deleteLater()
        self._day_cells.clear()

        month_name = calendar.month_name[self._cal_month]
        self.cal_title_lbl.setText(f"{month_name} {self._cal_year}")
        heat = self.coach.get_month_heatmap(self._cal_year, self._cal_month)
        first_wd, n_days = calendar.monthrange(self._cal_year, self._cal_month)
        today_iso = date.today().isoformat()

        for day in range(1, n_days + 1):
            slot = first_wd + (day - 1)
            r = 1 + slot // 7
            c = slot % 7
            info = heat.get(day, {})
            ds = info.get("date", f"{self._cal_year:04d}-{self._cal_month:02d}-{day:02d}")
            ratio = float(info.get("ratio", 0.0))
            mins = int(info.get("minutes", 0))

            btn = QPushButton(f"{day}\n{mins}m" if mins > 0 else f"{day}")
            btn.setFixedHeight(34)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            selected = ds == self._selected_date
            is_today = ds == today_iso
            if ratio >= 0.95:
                bg = "rgba(16, 185, 129, 98)"
            elif ratio > 0.0:
                bg = "rgba(56, 189, 248, 78)"
            else:
                bg = "rgba(255, 255, 255, 16)"
            border = "2px solid #e879f9" if selected else ("1.5px solid #38bdf8" if is_today else "1px solid rgba(148,163,184,42)")
            btn.setStyleSheet(
                f"QPushButton {{ background: {bg}; color: #ffffff; border: {border}; "
                "border-radius: 10px; font-size: 11px; font-weight: 700; padding: 2px; }"
                "QPushButton:hover { border-color: #7dd3fc; }"
            )
            btn.clicked.connect(lambda _c=False, d_iso=ds: self._select_date(d_iso))
            self.cal_grid.addWidget(btn, r, c)
            self._day_cells.append(btn)

    def _refresh_habits_list(self) -> None:
        self.habits_list.clear()
        for h in self.coach.list_habits():
            mark = "✓" if h.done_today else "•"
            it = QListWidgetItem(f"{mark} [{h.planned_time}]  {h.title} ({h.target_minutes}m)  —  Streak: {h.streak}d")
            it.setData(Qt.ItemDataRole.UserRole, h.id)
            it.setForeground(QColor("#6ee7b7" if h.done_today else "#e2e8f0"))
            self.habits_list.addItem(it)

    def _delete_selected_habit(self) -> None:
        cur = self.habits_list.currentItem()
        if cur is None:
            return
        hid = cur.data(Qt.ItemDataRole.UserRole)
        if hid is not None:
            self.coach.delete_habit(int(hid))
            self.refresh_all()
