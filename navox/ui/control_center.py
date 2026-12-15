"""Standalone PRO Navox Control Center: Aurora Glass Shell, Animated Pages, Focus Calendar & IELTS Vocab Studio."""

from __future__ import annotations

import os
import subprocess
import threading
import time
from typing import Any

from PySide6.QtCore import QPointF, QSize, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QRadialGradient
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from navox.config import AVAILABLE_VOICES, PROJECT_ROOT, NavoxConfig, save_env_value
from navox.core.apple_suite import AppleIntelligenceSuite
from navox.core.audio import (
    INPUT_CHUNK_BYTES,
    INPUT_SAMPLE_RATE,
    VoiceClarityFilter,
    friendly_source_name,
    get_default_source,
    list_audio_sources,
    select_preferred_source,
)
from navox.core.focus_coach import FocusCoachEngine, parse_vocab_batch_minutes
from navox.core.hotkey_ipc import send_ipc_command
from navox.core.memory import MemoryEngine
from navox.core.native_bridge import NativeAudioStream, native_available
from navox.core.skills_engine import SkillsEngine
from navox.core.voice_trainer import VoiceProfileEngine
from navox.ui.focus_studio import FocusCalendarPanel, FocusGateOverlay, VocabStudioPanel
from navox.ui.icons import make_icon

_VOICE_LABELS = {
    "Charon": "Charon (Male — Deep)",
    "Puck": "Puck (Male — Crisp)",
    "Fenrir": "Fenrir (Male — Warm)",
    "Orus": "Orus (Male — Firm)",
    "Aoede": "Aoede (Female)",
    "Kore": "Kore (Female)",
    "Zephyr": "Zephyr (Female)",
    "Leda": "Leda (Female)",
}


def _record_short_clip(mic_device: str, seconds: float = 2.0) -> bytes:
    """Record a short 16kHz PCM16 clip from the active PipeWire/USB mic and clean via native DSP."""
    sources = list_audio_sources()
    src = select_preferred_source(mic_device, sources, get_default_source())
    target_bytes = int(INPUT_SAMPLE_RATE * 2 * seconds)
    chunks: list[bytes] = []
    collected = 0
    dsp = VoiceClarityFilter(enabled=True)

    stream = NativeAudioStream.open_capture(device=src, sample_rate=INPUT_SAMPLE_RATE, channels=1, latency_msec=40)
    if stream is not None:
        try:
            while collected < target_bytes:
                raw = stream.read(INPUT_CHUNK_BYTES)
                if not raw:
                    break
                clean, _ = dsp.process(raw)
                chunks.append(clean)
                collected += len(clean)
            return b"".join(chunks)
        finally:
            stream.close()

    cmd = [
        "parecord",
        "--raw",
        f"--rate={INPUT_SAMPLE_RATE}",
        "--channels=1",
        "--format=s16le",
        "--latency-msec=40",
    ]
    if src:
        cmd.append(f"--device={src}")
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
    try:
        assert proc.stdout is not None
        while collected < target_bytes:
            raw = proc.stdout.read(INPUT_CHUNK_BYTES)
            if not raw:
                break
            clean, _ = dsp.process(raw)
            chunks.append(clean)
            collected += len(clean)
    finally:
        if proc.poll() is None:
            proc.terminate()
    return b"".join(chunks)


def _animate_page_entrance(_widget: QWidget) -> None:
    """Keep page transitions instant without QGraphicsEffect overhead on Wayland."""
    return


class NavoxControlWindow(QMainWindow):
    """PRO Apple/Raycast-inspired companion Control Center with vibrant aurora depth and clean spacing."""

    voice_result_signal = Signal(dict)

    def __init__(self, config: NavoxConfig, initial_tab: str = "") -> None:
        super().__init__()
        self.config = config
        self.voice_profile = VoiceProfileEngine(
            config.voiceprint_path,
            verify_speaker=config.speaker_verify_enabled,
            threshold=config.speaker_threshold,
        )
        self.skills = SkillsEngine(config.data_dir / "skills")
        self.memory = MemoryEngine(config.db_path)
        self.coach = FocusCoachEngine(config.db_path)
        self.apple = AppleIntelligenceSuite(
            api_key=config.gemini_api_key,
            text_model=config.text_model,
            output_dir=config.data_dir / "generated",
            preferred_languages=config.preferred_languages,
        )
        self._local_gate: FocusGateOverlay | None = None
        self._syncing_wake = False
        self._nav_items: list[tuple[str, QPushButton, str]] = []
        self._page_headers: dict[str, tuple[QLabel, QLabel]] = {}
        self.current_page_key = "power"

        self.setWindowTitle(f"{config.assistant_name} Control Center")
        self.setMinimumSize(620, 500)
        self.resize(1060, 720)
        self.setStyleSheet(
            """
            QWidget {
                background-color: transparent;
                color: #e4e4e7;
                font-family: 'Inter', 'Noto Sans', sans-serif;
                font-size: 13px;
            }
            QFrame#sidebarFrame {
                background-color: rgba(18, 20, 28, 232);
                border: 1px solid rgba(255, 255, 255, 28);
                border-radius: 18px;
            }
            QFrame.panelCard {
                background-color: rgba(24, 26, 36, 224);
                border: 1px solid rgba(255, 255, 255, 24);
                border-radius: 16px;
            }
            QScrollArea {
                background: transparent;
                border: none;
            }
            QPushButton#navBtn {
                background-color: transparent;
                color: #a1a1aa;
                border: 1px solid transparent;
                border-radius: 11px;
                padding: 10px 12px;
                text-align: left;
                font-size: 13px;
                font-weight: 600;
            }
            QPushButton#navBtn:hover {
                background-color: rgba(255, 255, 255, 14);
                color: #ffffff;
            }
            QPushButton#navBtnActive {
                background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 rgba(244,63,94,52), stop:0.55 rgba(168,85,247,48), stop:1 rgba(20,184,166,46));
                color: #ffffff;
                border: 1px solid rgba(244, 114, 182, 130);
                border-radius: 11px;
                padding: 10px 12px;
                text-align: left;
                font-size: 13px;
                font-weight: 700;
            }
            QLineEdit, QComboBox, QSpinBox, QListWidget {
                background-color: rgba(13, 15, 22, 230);
                color: #f4f4f5;
                border: 1px solid rgba(255, 255, 255, 32);
                border-radius: 10px;
                padding: 7px 10px;
            }
            QLineEdit:focus, QComboBox:focus, QSpinBox:focus {
                border: 1.5px solid #e879f9;
                background-color: rgba(19, 21, 30, 244);
            }
            QSpinBox::up-button, QSpinBox::down-button {
                width: 18px;
                background: rgba(255, 255, 255, 16);
                border-left: 1px solid rgba(255, 255, 255, 22);
            }
            QSpinBox::up-button:hover, QSpinBox::down-button:hover {
                background: rgba(255, 255, 255, 36);
            }
            QListWidget::item {
                padding: 7px 10px;
                border-radius: 8px;
                margin: 1px 0;
            }
            QListWidget::item:selected {
                background-color: rgba(168, 85, 247, 68);
                color: #ffffff;
            }
            QCheckBox {
                spacing: 9px;
                color: #f4f4f5;
                font-weight: 600;
            }
            QPushButton {
                background-color: rgba(34, 37, 50, 225);
                color: #f4f4f5;
                border: 1px solid rgba(255, 255, 255, 30);
                border-radius: 10px;
                padding: 7px 13px;
                font-weight: 600;
            }
            QPushButton:hover {
                background-color: rgba(48, 52, 68, 240);
                border-color: rgba(244, 114, 182, 130);
                color: #ffffff;
            }
            QPushButton#primaryBtn {
                background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #ec4899, stop:0.55 #8b5cf6, stop:1 #06b6d4);
                border-color: rgba(244, 114, 182, 175);
                color: #ffffff;
            }
            QPushButton#primaryBtn:hover {
                background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #f472b6, stop:0.55 #a78bfa, stop:1 #22d3ee);
            }
            QPushButton#powerOnBtn {
                background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #059669, stop:1 #0d9488);
                border-color: #34d399;
                color: #ffffff;
                font-size: 14px;
                padding: 12px 20px;
            }
            QPushButton#powerOffBtn {
                background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #be123c, stop:1 #e11d48);
                border-color: #fb7185;
                color: #ffffff;
                font-size: 14px;
                padding: 12px 20px;
            }
            QScrollBar:vertical {
                background: transparent;
                width: 7px;
                margin: 4px 1px;
            }
            QScrollBar::handle:vertical {
                background: rgba(255, 255, 255, 45);
                border-radius: 3px;
                min-height: 24px;
            }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
                height: 0px;
            }
            """
        )

        central = QWidget()
        self.setCentralWidget(central)
        self._shell_lay = QHBoxLayout(central)
        self._shell_lay.setContentsMargins(16, 16, 16, 16)
        self._shell_lay.setSpacing(14)

        # ---- Left PRO Multi-Accent Sidebar ----
        self.sidebar = QFrame()
        self.sidebar.setObjectName("sidebarFrame")
        self.sidebar.setFixedWidth(220)
        sb_lay = QVBoxLayout(self.sidebar)
        sb_lay.setContentsMargins(14, 16, 14, 14)
        sb_lay.setSpacing(9)

        brand_row = QHBoxLayout()
        brand_row.setSpacing(10)
        hdr_icon = QLabel()
        hdr_icon.setFixedSize(36, 36)
        hdr_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hdr_icon.setStyleSheet(
            "background: qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 rgba(244,63,94,115), stop:0.5 rgba(168,85,247,115), stop:1 rgba(20,184,166,115)); "
            "border: 1.5px solid rgba(255, 255, 255, 145); border-radius: 11px;"
        )
        hdr_icon.setPixmap(make_icon("sparkles", "#ffffff", 19).pixmap(19, 19))
        brand_col = QVBoxLayout()
        brand_col.setSpacing(1)
        hdr_title = QLabel(f"{config.assistant_name} Pro")
        hdr_title.setStyleSheet("font-size: 15.5px; font-weight: 800; color: #ffffff;")
        hdr_sub = QLabel("Control Studio")
        hdr_sub.setStyleSheet("font-size: 11px; color: #f0abfc; font-weight: 700;")
        brand_col.addWidget(hdr_title)
        brand_col.addWidget(hdr_sub)
        brand_row.addWidget(hdr_icon)
        brand_row.addLayout(brand_col, 1)
        sb_lay.addLayout(brand_row)

        self.daemon_badge = QLabel("CHECKING...")
        self.daemon_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.daemon_badge.setStyleSheet("padding: 6px 10px; border-radius: 10px; font-size: 11px; font-weight: 700;")
        sb_lay.addWidget(self.daemon_badge)

        sep = QFrame()
        sep.setFixedHeight(1)
        sep.setStyleSheet("background: rgba(255, 255, 255, 24);")
        sb_lay.addWidget(sep)

        self.stack = QStackedWidget()
        self.focus_tab = FocusCalendarPanel(coach=self.coach, apple_suite=self.apple)
        self.focus_tab.start_focus_requested.connect(self._on_start_focus_block)
        self.focus_tab.practice_vocab_requested.connect(self._on_practice_vocab_now)
        self.focus_tab.open_pomodoro_requested.connect(self._on_open_pomodoro)

        self.vocab_tab = VocabStudioPanel(coach=self.coach, apple_suite=self.apple)
        self.vocab_tab.practice_word_requested.connect(self._on_practice_vocab_card)

        pages = (
            ("power", "Power && Eco", "power", "#38bdf8", "Background service, Eco mode & battery savings", self._build_power_tab()),
            ("focus", "Focus Calendar", "clock", "#34d399", "Daily discipline, planner, streaks & focus timers", self.focus_tab),
            ("vocab", "IELTS Vocab Studio", "sparkles", "#e879f9", "Line-by-line vocabulary builder & Active Recall", self.vocab_tab),
            ("voice", "Voice && Wake", "waveform", "#a5b4fc", "Voiceprint enrollment & speaker verification", self._build_voice_tab()),
            ("settings", "Settings", "settings", "#93c5fd", "API, language, microphone & system preferences", self._build_settings_tab()),
            ("skills", "AI && Skills", "bolt", "#fbbf24", "Autonomous skills learned by Navox", self._build_skills_tab()),
        )

        for key, label, icon_name, icon_clr, subtitle, widget in pages:
            wrapped = self._wrap_page(key, label.replace("&&", "&"), subtitle, icon_clr, widget)
            self.stack.addWidget(wrapped)
            btn = QPushButton(f"  {label}")
            btn.setObjectName("navBtn")
            btn.setIcon(make_icon(icon_name, icon_clr, 17))
            btn.setIconSize(QSize(17, 17))
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, k=key: self.select_page(k))
            sb_lay.addWidget(btn)
            self._nav_items.append((key, btn, label))

        sb_lay.addStretch(1)

        quick_gate_btn = QPushButton("Practice IELTS Word")
        quick_gate_btn.setIcon(make_icon("sparkles", "#e879f9", 16))
        quick_gate_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        quick_gate_btn.setStyleSheet(
            "QPushButton { background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 rgba(236,72,153,82), stop:0.55 rgba(168,85,247,85), stop:1 rgba(20,184,166,75)); "
            "color: #ffffff; border: 1px solid rgba(244, 114, 182, 130); border-radius: 11px; padding: 10px 12px; font-weight: 700; }"
            "QPushButton:hover { border-color: #ffffff; }"
        )
        quick_gate_btn.clicked.connect(self._on_practice_vocab_now)
        sb_lay.addWidget(quick_gate_btn)
        self._shell_lay.addWidget(self.sidebar)
        self._shell_lay.addWidget(self.stack, 1)

        if initial_tab in {"power", "focus", "vocab", "voice", "settings", "skills"}:
            self.select_page(initial_tab)
        else:
            self.select_page("power")

        self.voice_result_signal.connect(self._on_voice_action_done)

        self._poll = QTimer(self)
        self._poll.setInterval(1200)
        self._poll.timeout.connect(self._refresh_daemon_status)
        self._poll.start()
        self._refresh_daemon_status()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        compact = self.width() < 860
        target_sb = 176 if compact else 220
        if self.sidebar.width() != target_sb:
            self.sidebar.setFixedWidth(target_sb)
        m = 10 if compact else 16
        self._shell_lay.setContentsMargins(m, m, m, m)
        self._shell_lay.setSpacing(10 if compact else 14)

    def paintEvent(self, _event) -> None:
        """Multi-tone Obsidian Prism backdrop with emerald, amber-rose, and violet ambient washes."""
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = float(self.width()), float(self.height())
        base = QLinearGradient(0, 0, w, h)
        base.setColorAt(0.0, QColor(12, 13, 19))
        base.setColorAt(0.5, QColor(18, 16, 26))
        base.setColorAt(1.0, QColor(13, 19, 24))
        p.fillRect(self.rect(), base)

        glow_rose = QRadialGradient(QPointF(w * 0.14, h * 0.16), max(w, h) * 0.48)
        glow_rose.setColorAt(0.0, QColor(244, 63, 94, 34))
        glow_rose.setColorAt(1.0, QColor(244, 63, 94, 0))
        p.fillRect(self.rect(), glow_rose)

        glow_teal = QRadialGradient(QPointF(w * 0.85, h * 0.14), max(w, h) * 0.46)
        glow_teal.setColorAt(0.0, QColor(16, 185, 129, 32))
        glow_teal.setColorAt(1.0, QColor(16, 185, 129, 0))
        p.fillRect(self.rect(), glow_teal)

        glow_violet = QRadialGradient(QPointF(w * 0.78, h * 0.88), max(w, h) * 0.56)
        glow_violet.setColorAt(0.0, QColor(168, 85, 247, 38))
        glow_violet.setColorAt(1.0, QColor(168, 85, 247, 0))
        p.fillRect(self.rect(), glow_violet)

        glow_amber = QRadialGradient(QPointF(w * 0.20, h * 0.90), max(w, h) * 0.45)
        glow_amber.setColorAt(0.0, QColor(245, 158, 11, 26))
        glow_amber.setColorAt(1.0, QColor(245, 158, 11, 0))
        p.fillRect(self.rect(), glow_amber)
        p.end()

    def _wrap_page(self, key: str, title: str, subtitle: str, accent: str, body: QWidget) -> QWidget:
        wrap = QWidget()
        lay = QVBoxLayout(wrap)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        hdr_card = QFrame()
        hdr_card.setObjectName("pageHeaderCard")
        hdr_card.setStyleSheet(
            f"QFrame#pageHeaderCard {{ background: rgba(24, 26, 36, 210); border: 1px solid rgba(255, 255, 255, 24); "
            f"border-left: 4px solid {accent}; border-radius: 14px; }}"
        )
        hdr = QVBoxLayout(hdr_card)
        hdr.setContentsMargins(16, 10, 16, 10)
        hdr.setSpacing(2)
        t_lbl = QLabel(title)
        t_lbl.setStyleSheet("font-size: 19px; font-weight: 800; color: #ffffff; background: transparent; border: none;")
        s_lbl = QLabel(subtitle)
        s_lbl.setWordWrap(True)
        s_lbl.setStyleSheet("font-size: 12px; color: #a1a1aa; background: transparent; border: none;")
        hdr.addWidget(t_lbl)
        hdr.addWidget(s_lbl)
        lay.addWidget(hdr_card)

        page_scroll = QScrollArea()
        page_scroll.setWidgetResizable(True)
        page_scroll.setFrameShape(QFrame.Shape.NoFrame)
        page_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        page_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        body_host = QWidget()
        body_host.setStyleSheet("background: transparent;")
        bh_lay = QVBoxLayout(body_host)
        bh_lay.setContentsMargins(0, 0, 4, 0)
        bh_lay.setSpacing(0)
        bh_lay.addWidget(body)
        page_scroll.setWidget(body_host)
        lay.addWidget(page_scroll, 1)

        self._page_headers[key] = (t_lbl, s_lbl)
        return wrap

    def select_page(self, key: str) -> None:
        for idx, (k, btn, _lbl) in enumerate(self._nav_items):
            active = k == key
            if active:
                self.stack.setCurrentIndex(idx)
                self.current_page_key = key
                w = self.stack.currentWidget()
                if w is not None:
                    _animate_page_entrance(w)
            btn.setObjectName("navBtnActive" if active else "navBtn")
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        if key == "focus":
            self.focus_tab.refresh_all()
        elif key == "vocab":
            self.vocab_tab.refresh_all()

    @staticmethod
    def _make_toggle_row(title: str, subtitle: str, checked: bool) -> tuple[QWidget, QCheckBox]:
        """Create a spacious two-line toggle card row so long descriptions wrap cleanly without clipping."""
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(4, 3, 4, 3)
        lay.setSpacing(2)
        cb = QCheckBox(title)
        cb.setChecked(checked)
        lay.addWidget(cb)
        if subtitle:
            sub = QLabel(subtitle)
            sub.setWordWrap(True)
            sub.setStyleSheet("font-size: 11.5px; color: #94a3b8; padding-left: 26px;")
            lay.addWidget(sub)
        return box, cb

    # ------------------------------------------------------------------
    # Page 1: Power & Eco
    # ------------------------------------------------------------------
    def _build_power_tab(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(14)

        card = QFrame()
        card.setProperty("class", "panelCard")
        c_lay = QVBoxLayout(card)
        c_lay.setContentsMargins(18, 16, 18, 16)
        c_lay.setSpacing(12)

        desc = QLabel(
            f"{self.config.assistant_name} Eco Mode: Pressing Alt+Space opens the lightweight Spotlight launcher. "
            "Microphone & Gemini Live connect only when you trigger voice or send a request."
        )
        desc.setWordWrap(True)
        desc.setStyleSheet("color: #e2e8f0; font-size: 13px; line-height: 1.45;")
        c_lay.addWidget(desc)

        native_ok = native_available()
        native_lbl = QLabel(
            "Native C++20 Core Active: Wayland LayerShellQt  •  KWin ScreenShot2 + LibTesseract  •  WebRTC AEC3 + PipeWire  •  C++ uinput"
            if native_ok
            else "Fallback Python Mode (native/build.sh orqali C++20 core'ni yoqish mumkin)"
        )
        native_lbl.setWordWrap(True)
        native_lbl.setStyleSheet(
            "background: rgba(16, 185, 129, 34); color: #a7f3d0; border: 1px solid rgba(52, 211, 153, 105); "
            "border-radius: 11px; padding: 9px 13px; font-size: 12px; font-weight: 600;"
            if native_ok
            else "background: rgba(245, 158, 11, 32); color: #fde68a; border: 1px solid rgba(251, 191, 36, 95); "
            "border-radius: 11px; padding: 9px 13px; font-size: 12px; font-weight: 600;"
        )
        c_lay.addWidget(native_lbl)

        eco_box = QFrame()
        eco_box.setObjectName("ecoBox")
        eco_box.setStyleSheet(
            "QFrame#ecoBox { background: rgba(30, 32, 46, 220); border: 1px solid rgba(255, 255, 255, 28); border-radius: 13px; }"
        )
        e_lay = QVBoxLayout(eco_box)
        e_lay.setContentsMargins(12, 10, 12, 10)
        wake_row, self.power_wake_check = self._make_toggle_row(
            "Background Wake Word ('Hey Navox')",
            "Keeps the mic listening while asleep (uses slightly more battery). Turn OFF for lightweight Eco mode.",
            self.config.wake_word_enabled,
        )
        self.power_wake_check.toggled.connect(self._on_power_wake_toggled)
        e_lay.addWidget(wake_row)
        c_lay.addWidget(eco_box)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        self.power_toggle_btn = QPushButton(f"Turn {self.config.assistant_name} OFF")
        self.power_toggle_btn.setIcon(make_icon("power", "#ffffff", 18))
        self.power_toggle_btn.setIconSize(QSize(18, 18))
        self.power_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.power_toggle_btn.clicked.connect(self._toggle_daemon)

        self.wake_now_btn = QPushButton("Open Spotlight HUD")
        self.wake_now_btn.setIcon(make_icon("sparkles", "#7dd3fc", 17))
        self.wake_now_btn.setIconSize(QSize(17, 17))
        self.wake_now_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.wake_now_btn.clicked.connect(lambda: send_ipc_command({"action": "wake"}))

        btn_row.addWidget(self.power_toggle_btn, 1)
        btn_row.addWidget(self.wake_now_btn)
        c_lay.addLayout(btn_row)
        lay.addWidget(card)

        info_card = QFrame()
        info_card.setProperty("class", "panelCard")
        i_lay = QFormLayout(info_card)
        i_lay.setContentsMargins(18, 16, 18, 16)
        i_lay.setSpacing(11)
        self.active_mic_lbl = QLabel()
        self.active_mic_lbl.setWordWrap(True)
        self.active_voice_lbl = QLabel(f"{self.config.voice_name}")
        self.hotkey_lbl = QLabel("Alt + Space (Spotlight)  •  Ctrl + Alt + C (Compose)  •  Hold Super (Voice)")
        self.hotkey_lbl.setWordWrap(True)
        self.hotkey_lbl.setStyleSheet("color: #7dd3fc; font-weight: 600;")
        i_lay.addRow("Active Microphone:", self.active_mic_lbl)
        i_lay.addRow("Active Voice:", self.active_voice_lbl)
        i_lay.addRow("Shortcuts:", self.hotkey_lbl)
        lay.addWidget(info_card)
        lay.addStretch(1)
        return page

    # ------------------------------------------------------------------
    # Page 4: Voice Training Studio
    # ------------------------------------------------------------------
    def _build_voice_tab(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        card = QFrame()
        card.setProperty("class", "panelCard")
        c_lay = QVBoxLayout(card)
        c_lay.setContentsMargins(18, 16, 18, 16)
        c_lay.setSpacing(12)

        intro = QLabel(
            f"Teach {self.config.assistant_name} your own voice — when wake-word mode is enabled, it responds to your voice "
            "and ignores background speech or TV audio."
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color: #e2e8f0; font-size: 13px; line-height: 1.4;")
        c_lay.addWidget(intro)

        self.voice_stats_lbl = QLabel("")
        self.voice_stats_lbl.setWordWrap(True)
        self.voice_stats_lbl.setStyleSheet(
            "background-color: rgba(28, 40, 72, 225); border: 1px solid rgba(165,180,252,95); border-radius: 11px; "
            "padding: 12px; font-weight: 600; color: #bae6fd;"
        )
        c_lay.addWidget(self.voice_stats_lbl)

        rec_row = QHBoxLayout()
        rec_row.setSpacing(9)
        self.enroll_btn = QPushButton("Record Wake Sample (2.0s)")
        self.enroll_btn.setObjectName("primaryBtn")
        self.enroll_btn.setIcon(make_icon("mic", "#ffffff", 16))
        self.enroll_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.enroll_btn.clicked.connect(lambda: self._start_voice_capture("enroll"))

        self.test_voice_btn = QPushButton("Test My Voice (2.0s)")
        self.test_voice_btn.setIcon(make_icon("waveform", "#c4b5fd", 16))
        self.test_voice_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.test_voice_btn.clicked.connect(lambda: self._start_voice_capture("test"))

        self.reset_voice_btn = QPushButton("Reset")
        self.reset_voice_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reset_voice_btn.clicked.connect(self._reset_voiceprint)

        rec_row.addWidget(self.enroll_btn, 1)
        rec_row.addWidget(self.test_voice_btn)
        rec_row.addWidget(self.reset_voice_btn)
        c_lay.addLayout(rec_row)

        self.voice_feedback_lbl = QLabel(
            f"Maslahat: Oddiy gaplashish masofasidan 3 marta 'Hey {self.config.assistant_name}' deb yozib oling."
        )
        self.voice_feedback_lbl.setWordWrap(True)
        self.voice_feedback_lbl.setStyleSheet("color: #cbd5e1; font-size: 12px;")
        c_lay.addWidget(self.voice_feedback_lbl)

        v_row, self.verify_check = self._make_toggle_row(
            f"Require enrolled voiceprint to wake {self.config.assistant_name}",
            "Ovoz izi yozilgandan keyin faqat sizning ovozingizni qabul qiladi.",
            self.config.speaker_verify_enabled,
        )
        self.verify_check.toggled.connect(self._save_voice_prefs)
        c_lay.addWidget(v_row)

        sens_row = QHBoxLayout()
        self.thresh_lbl = QLabel(f"Voice Match Strictness: {int(self.config.speaker_threshold * 100)}%")
        self.thresh_slider = QSlider(Qt.Orientation.Horizontal)
        self.thresh_slider.setRange(45, 85)
        self.thresh_slider.setValue(int(self.config.speaker_threshold * 100))
        self.thresh_slider.valueChanged.connect(self._on_thresh_changed)
        sens_row.addWidget(self.thresh_lbl)
        sens_row.addWidget(self.thresh_slider, 1)
        c_lay.addLayout(sens_row)

        lay.addWidget(card)
        lay.addStretch(1)
        self._refresh_voice_stats()
        return page

    # ------------------------------------------------------------------
    # Page 5: Grouped Settings
    # ------------------------------------------------------------------
    def _build_settings_tab(self) -> QWidget:
        outer = QWidget()
        outer_lay = QVBoxLayout(outer)
        outer_lay.setContentsMargins(0, 0, 0, 0)
        outer_lay.setSpacing(10)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        host = QWidget()
        lay = QVBoxLayout(host)
        lay.setContentsMargins(0, 0, 8, 0)
        lay.setSpacing(12)

        # Group 1: Identity & Models
        g1 = QFrame()
        g1.setProperty("class", "panelCard")
        f1 = QFormLayout(g1)
        f1.setContentsMargins(16, 14, 16, 14)
        f1.setSpacing(10)

        self.api_edit = QLineEdit(self.config.gemini_api_key)
        self.api_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.name_edit = QLineEdit(self.config.assistant_name)
        self.user_edit = QLineEdit(self.config.user_name)
        self.model_edit = QLineEdit(self.config.live_model)

        f1.addRow("Gemini API Key:", self.api_edit)
        f1.addRow("Assistant Name:", self.name_edit)
        f1.addRow("User Name:", self.user_edit)
        f1.addRow("Live Model:", self.model_edit)
        lay.addWidget(g1)

        # Group 2: Audio & Languages
        g2 = QFrame()
        g2.setProperty("class", "panelCard")
        f2 = QFormLayout(g2)
        f2.setContentsMargins(16, 14, 16, 14)
        f2.setSpacing(10)

        self.voice_combo = QComboBox()
        for v in AVAILABLE_VOICES:
            self.voice_combo.addItem(_VOICE_LABELS.get(v, v), v)
        idx = self.voice_combo.findData(self.config.voice_name)
        if idx >= 0:
            self.voice_combo.setCurrentIndex(idx)
        f2.addRow("Voice:", self.voice_combo)

        self.mic_combo = QComboBox()
        self.mic_combo.addItem("Auto (Prefer USB Mic)", "auto")
        for src in list_audio_sources():
            self.mic_combo.addItem(f"{friendly_source_name(src)} ({src})", src)
        midx = self.mic_combo.findData(self.config.mic_device)
        if midx >= 0:
            self.mic_combo.setCurrentIndex(midx)
        f2.addRow("Microphone:", self.mic_combo)

        pref_wrap = QWidget()
        pref_grid = QGridLayout(pref_wrap)
        pref_grid.setContentsMargins(0, 2, 0, 2)
        pref_grid.setHorizontalSpacing(14)
        pref_grid.setVerticalSpacing(6)
        self.lang_checks: dict[str, QCheckBox] = {}
        active_langs = {x.strip().lower() for x in (self.config.preferred_languages or ["en", "uz"])}
        lang_choices = (
            ("en", "English"),
            ("uz", "Uzbek"),
            ("ru", "Russian"),
            ("tr", "Turkish"),
            ("ar", "Arabic"),
            ("de", "German"),
        )
        known_codes = {c for c, _ in lang_choices} | {lbl.lower() for _, lbl in lang_choices}
        for i, (code, label) in enumerate(lang_choices):
            cb = QCheckBox(label)
            cb.setChecked(code in active_langs or label.lower() in active_langs)
            self.lang_checks[code] = cb
            pref_grid.addWidget(cb, i // 3, i % 3)
        extra_langs = [x for x in (self.config.preferred_languages or []) if x.strip().lower() not in known_codes]
        self.extra_lang_edit = QLineEdit(", ".join(extra_langs))
        self.extra_lang_edit.setPlaceholderText("Extra languages (e.g. French, Spanish)")
        pref_grid.addWidget(self.extra_lang_edit, 2, 0, 1, 3)
        f2.addRow("Preferred Languages:", pref_wrap)

        self.wake_edit = QLineEdit(", ".join(self.config.wake_words))
        f2.addRow("Wake Words:", self.wake_edit)

        self.sleep_spin = QSpinBox()
        self.sleep_spin.setRange(5, 300)
        self.sleep_spin.setSuffix(" sec")
        self.sleep_spin.setValue(self.config.idle_sleep_seconds)
        f2.addRow("Auto-Sleep:", self.sleep_spin)
        lay.addWidget(g2)

        # Group 3: Clean Wrapped Toggles
        g3 = QFrame()
        g3.setProperty("class", "panelCard")
        g3_lay = QVBoxLayout(g3)
        g3_lay.setContentsMargins(16, 14, 16, 14)
        g3_lay.setSpacing(8)

        w1, self.wake_check = self._make_toggle_row(
            "Background Wake Word ('Hey Navox')",
            "Listen for wake phrase while asleep (uses slightly more battery).",
            self.config.wake_word_enabled,
        )
        self.wake_check.toggled.connect(
            lambda chk: (
                self.power_wake_check.blockSignals(True),
                self.power_wake_check.setChecked(bool(chk)),
                self.power_wake_check.blockSignals(False),
            )
            if hasattr(self, "power_wake_check")
            else None
        )
        w2, self.dsp_check = self._make_toggle_row(
            "Voice clarity DSP (noise filter + AGC)",
            "Reduces background noise and boosts speech clarity.",
            self.config.voice_clarity_dsp,
        )
        w3, self.confirm_check = self._make_toggle_row(
            "Confirm risky shell commands",
            "Ask confirmation before running potentially destructive terminal commands.",
            self.config.confirm_risky_commands,
        )
        w4, self.wake_sound_check = self._make_toggle_row(
            "Play chime sound on wake/sleep",
            "Play a soft chime when Navox wakes or goes to sleep.",
            self.config.wake_sound_enabled,
        )
        w5, self.aura_check = self._make_toggle_row(
            "Screen Edge Aura",
            "Apple Intelligence-style glowing edge aura around the display.",
            self.config.screen_aura_enabled,
        )
        w6, self.reduce_check = self._make_toggle_row(
            "Reduce Interruptions",
            "Only surface urgent/important notifications during focus.",
            self.config.reduce_interruptions_enabled,
        )
        w7, self.foundation_check = self._make_toggle_row(
            "Foundation Models Local API (127.0.0.1:8765)",
            "Enable local HTTP AI API server for third-party scripts and apps.",
            self.config.foundation_api_enabled,
        )
        w8, self.dev_check = self._make_toggle_row(
            "Developer Mode (Git & Docker)",
            "Expose Git and Docker developer tools in Spotlight & voice commands.",
            self.config.developer_mode_enabled,
        )
        for row_w in (w1, w2, w3, w4, w5, w6, w7, w8):
            g3_lay.addWidget(row_w)
        lay.addWidget(g3)

        scroll.setWidget(host)
        outer_lay.addWidget(scroll, 1)

        bottom = QHBoxLayout()
        bottom.setSpacing(10)
        self.rag_btn = QPushButton("Index Local Docs (RAG)")
        self.rag_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.rag_btn.clicked.connect(self._index_docs)
        self.save_btn = QPushButton("Save && Restart Navox")
        self.save_btn.setObjectName("primaryBtn")
        self.save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.save_btn.clicked.connect(self._save_settings)
        self.settings_status = QLabel("")
        self.settings_status.setWordWrap(True)
        self.settings_status.setStyleSheet("color: #6ee7b7; font-size: 12px; font-weight: 600;")
        bottom.addWidget(self.rag_btn)
        bottom.addWidget(self.settings_status, 1)
        bottom.addWidget(self.save_btn)
        outer_lay.addLayout(bottom)
        return outer

    # ------------------------------------------------------------------
    # Page 6: Learned Infinity Skills
    # ------------------------------------------------------------------
    def _build_skills_tab(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        card = QFrame()
        card.setProperty("class", "panelCard")
        c_lay = QVBoxLayout(card)
        c_lay.setContentsMargins(16, 14, 16, 14)
        c_lay.setSpacing(10)

        top = QHBoxLayout()
        lbl = QLabel("Autonomous skills learned and saved by Navox:")
        lbl.setStyleSheet("color: #e2e8f0; font-weight: 600;")
        ref_btn = QPushButton("Refresh")
        ref_btn.setIcon(make_icon("refresh", "#7dd3fc", 14))
        ref_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        ref_btn.clicked.connect(self._refresh_skills)
        del_btn = QPushButton("Delete Selected")
        del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        del_btn.clicked.connect(self._delete_selected_skill)
        top.addWidget(lbl, 1)
        top.addWidget(ref_btn)
        top.addWidget(del_btn)
        c_lay.addLayout(top)

        self.skills_list = QListWidget()
        c_lay.addWidget(self.skills_list, 1)
        self._refresh_skills()
        lay.addWidget(card, 1)
        return page

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    def _is_daemon_running(self) -> bool:
        return send_ipc_command({"action": "ping"})

    def _refresh_daemon_status(self) -> None:
        running = self._is_daemon_running()
        sources = list_audio_sources()
        pref = select_preferred_source(self.config.mic_device, sources, get_default_source())
        self.active_mic_lbl.setText(f"{friendly_source_name(pref)} ({pref or 'default'})")

        if running:
            eco_tag = "ECO" if not self.config.wake_word_enabled else "WAKE"
            self.daemon_badge.setText(f"● RUNNING ({eco_tag})")
            self.daemon_badge.setStyleSheet(
                "background: rgba(16, 185, 129, 55); color: #a7f3d0; "
                "border: 1px solid rgba(52, 211, 153, 150); padding: 6px 10px; border-radius: 10px; font-weight: 700;"
            )
            self.power_toggle_btn.setText(f"Turn {self.config.assistant_name} OFF (Stop Background)")
            self.power_toggle_btn.setObjectName("powerOffBtn")
            self.wake_now_btn.setEnabled(True)
            self.wake_now_btn.setVisible(True)
        else:
            self.daemon_badge.setText("● STOPPED")
            self.daemon_badge.setStyleSheet(
                "background: rgba(244, 63, 94, 48); color: #fda4af; "
                "border: 1px solid rgba(251, 113, 133, 140); padding: 6px 10px; border-radius: 10px; font-weight: 700;"
            )
            self.power_toggle_btn.setText(f"Turn {self.config.assistant_name} ON")
            self.power_toggle_btn.setObjectName("powerOnBtn")
            self.wake_now_btn.setEnabled(False)
            self.wake_now_btn.setVisible(False)
        self.power_toggle_btn.style().unpolish(self.power_toggle_btn)
        self.power_toggle_btn.style().polish(self.power_toggle_btn)

    def _toggle_daemon(self) -> None:
        if self._is_daemon_running():
            send_ipc_command({"action": "shutdown"})
            QTimer.singleShot(500, self._refresh_daemon_status)
        else:
            run_sh = PROJECT_ROOT / "run.sh"
            subprocess.Popen([str(run_sh)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            QTimer.singleShot(1100, self._refresh_daemon_status)

    def _refresh_voice_stats(self) -> None:
        st = self.voice_profile.stats()
        if st["enrolled"]:
            self.voice_stats_lbl.setText(
                f"Voiceprint Enrolled  •  Samples: {st['samples_count']}  •  "
                f"Adaptive Updates: {st['adapt_count']}  •  Templates: {st['templates']}"
            )
        else:
            self.voice_stats_lbl.setText(f"Not enrolled yet — record 2–3 samples saying 'Hey {self.config.assistant_name}' below.")

    def _start_voice_capture(self, mode: str) -> None:
        self.enroll_btn.setEnabled(False)
        self.test_voice_btn.setEnabled(False)
        self.voice_feedback_lbl.setText(f"Listening for 2.0s... Say 'Hey {self.config.assistant_name}' clearly!")

        def _worker() -> None:
            try:
                pcm = _record_short_clip(self.config.mic_device, seconds=2.0)
                if mode == "enroll":
                    res = self.voice_profile.enroll_sample(pcm)
                    res["mode"] = "enroll"
                else:
                    score = self.voice_profile.score_speaker(pcm)
                    tpl = self.voice_profile.match_wake_template(pcm)
                    res = {"ok": True, "mode": "test", "speaker_score": score, "wake_score": tpl}
            except Exception as exc:
                res = {"ok": False, "mode": mode, "error": str(exc)}
            self.voice_result_signal.emit(res)

        threading.Thread(target=_worker, daemon=True).start()

    @Slot(dict)
    def _on_voice_action_done(self, res: dict) -> None:
        self.enroll_btn.setEnabled(True)
        self.test_voice_btn.setEnabled(True)
        if not res.get("ok"):
            self.voice_feedback_lbl.setText(f"⚠ {res.get('error', 'Failed')}")
            return
        if res.get("mode") == "enroll":
            self._refresh_voice_stats()
            self.voice_feedback_lbl.setText(f"✓ Voice sample saved! Total samples: {res['samples_count']}.")
            send_ipc_command({"action": "reload_voice"})
        else:
            sp = int(round(res.get("speaker_score", 0.0) * 100))
            wk = int(round(res.get("wake_score", 0.0) * 100))
            passed = sp >= int(self.config.speaker_threshold * 100)
            status = "MATCHED ✓" if passed else "Low"
            self.voice_feedback_lbl.setText(f"Speaker Similarity: {sp}% ({status})  •  Wake-Phrase Match: {wk}%")

    def _reset_voiceprint(self) -> None:
        self.voice_profile.clear()
        self._refresh_voice_stats()
        self.voice_feedback_lbl.setText("Voiceprint cleared.")
        send_ipc_command({"action": "reload_voice"})

    def _on_thresh_changed(self, val: int) -> None:
        self.thresh_lbl.setText(f"Voice Match Strictness: {val}%")
        self._save_voice_prefs()

    def _save_voice_prefs(self) -> None:
        verify = self.verify_check.isChecked()
        thresh = round(self.thresh_slider.value() / 100.0, 2)
        self.config.speaker_verify_enabled = verify
        self.config.speaker_threshold = thresh
        self.voice_profile.verify_speaker = verify
        self.voice_profile.threshold = thresh
        save_env_value("NAVOX_SPEAKER_VERIFY", "true" if verify else "false")
        save_env_value("NAVOX_SPEAKER_THRESHOLD", str(thresh))
        send_ipc_command({"action": "reload_voice"})

    def _on_power_wake_toggled(self, checked: bool) -> None:
        if self._syncing_wake:
            return
        self._syncing_wake = True
        try:
            en = bool(checked)
            self.config.wake_word_enabled = en
            save_env_value("NAVOX_WAKE_WORD_ENABLED", "true" if en else "false")
            if hasattr(self, "wake_check"):
                self.wake_check.blockSignals(True)
                self.wake_check.setChecked(en)
                self.wake_check.blockSignals(False)
            send_ipc_command({"action": "reload_voice"})
            self._refresh_daemon_status()
        finally:
            self._syncing_wake = False

    def _index_docs(self) -> None:
        self.rag_btn.setEnabled(False)
        total_files = 0
        total_chunks = 0
        for d in self.config.indexed_dirs:
            res = self.memory.index_directory(d)
            total_files += res.get("indexed_files", 0)
            total_chunks += res.get("total_chunks", 0)
        self.settings_status.setText(f"Indexed: {total_files} files ({total_chunks} chunks).")
        self.rag_btn.setEnabled(True)

    def _save_settings(self) -> None:
        save_env_value("GEMINI_API_KEY", self.api_edit.text().strip())
        save_env_value("NAVOX_NAME", self.name_edit.text().strip() or "Navox")
        save_env_value("NAVOX_USER_NAME", self.user_edit.text().strip() or "User")
        save_env_value("NAVOX_VOICE", str(self.voice_combo.currentData() or "Charon"))
        save_env_value("NAVOX_MIC_DEVICE", str(self.mic_combo.currentData() or "auto"))
        save_env_value("NAVOX_LIVE_MODEL", self.model_edit.text().strip() or self.config.live_model)
        chosen_langs = [code for code, cb in self.lang_checks.items() if cb.isChecked()]
        for extra in self.extra_lang_edit.text().split(","):
            clean_ex = extra.strip()
            if clean_ex and clean_ex not in chosen_langs:
                chosen_langs.append(clean_ex)
        if not chosen_langs:
            chosen_langs = ["en", "uz"]
        save_env_value("NAVOX_PREFERRED_LANGUAGES", ",".join(chosen_langs))
        wake_raw = self.wake_edit.text().strip() or "hey navox"
        save_env_value("NAVOX_WAKE_WORDS", wake_raw)
        save_env_value("NAVOX_IDLE_SLEEP_SEC", str(int(self.sleep_spin.value())))
        save_env_value("NAVOX_WAKE_WORD_ENABLED", "true" if self.wake_check.isChecked() else "false")
        save_env_value("NAVOX_VOICE_CLARITY", "true" if self.dsp_check.isChecked() else "false")
        save_env_value("NAVOX_CONFIRM_RISKY_COMMANDS", "true" if self.confirm_check.isChecked() else "false")
        save_env_value("NAVOX_WAKE_SOUND", "true" if self.wake_sound_check.isChecked() else "false")
        save_env_value("NAVOX_SCREEN_AURA", "true" if self.aura_check.isChecked() else "false")
        save_env_value("NAVOX_REDUCE_INTERRUPTIONS", "true" if self.reduce_check.isChecked() else "false")
        save_env_value("NAVOX_FOUNDATION_API", "true" if self.foundation_check.isChecked() else "false")
        save_env_value("NAVOX_DEVELOPER_MODE", "true" if self.dev_check.isChecked() else "false")
        self.config = NavoxConfig.load()
        self.active_voice_lbl.setText(self.config.voice_name)
        self.settings_status.setText("Saved! Restarting background service...")

        if self._is_daemon_running():
            send_ipc_command({"action": "shutdown"})
            time.sleep(0.45)
        run_sh = PROJECT_ROOT / "run.sh"
        subprocess.Popen([str(run_sh)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        QTimer.singleShot(1100, self._refresh_daemon_status)

    def _refresh_skills(self) -> None:
        self.skills_list.clear()
        self.skills._load()
        for s in self.skills.list_skills():
            item = QListWidgetItem(f"[{s['kind']}] {s['name']} (uses: {s['uses']}) — {s['description']}")
            item.setData(Qt.ItemDataRole.UserRole, s["name"])
            self.skills_list.addItem(item)

    def _delete_selected_skill(self) -> None:
        cur = self.skills_list.currentItem()
        if not cur:
            return
        name = cur.data(Qt.ItemDataRole.UserRole)
        if name:
            self.skills.delete_skill(name)
            self._refresh_skills()

    def _on_open_pomodoro(self) -> None:
        if not send_ipc_command({"action": "show_pomodoro"}):
            self._ensure_local_gate()

    def _on_start_focus_block(self, item: dict) -> None:
        target = str(item.get("launch_target") or "").strip()
        batch_mins = parse_vocab_batch_minutes(target, int(item.get("duration_minutes") or 10))
        if batch_mins is not None:
            self._ensure_local_gate().show_challenge(
                allow_ahead=True,
                continuous=True,
                batch_minutes=batch_mins,
            )
            return
        ok = send_ipc_command({"action": "start_focus", **item})
        if not ok and target.startswith("http"):
            subprocess.Popen(["xdg-open", target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def _on_batch_finished(self, info: dict[str, Any]) -> None:
        self.focus_tab.refresh_all()
        self.vocab_tab.refresh_all()
        mins = int(info.get("minutes") or 0)
        solved = int(info.get("solved") or 0)
        self.vocab_tab.status_lbl.setText(
            f"✓ {mins}-min Vocab Batch completed ({solved} words) • Streak: {info.get('streak', 0)}d!"
        )

    def _ensure_local_gate(self) -> FocusGateOverlay:
        if self._local_gate is None:
            self._local_gate = FocusGateOverlay(self.coach, apple_suite=self.apple)
            self._local_gate.batch_finished.connect(self._on_batch_finished)
            self._local_gate.closed.connect(lambda: (self.focus_tab.refresh_all(), self.vocab_tab.refresh_all()))
        return self._local_gate

    def _on_practice_vocab_now(self) -> None:
        self._ensure_local_gate().show_challenge(allow_ahead=True, continuous=True)

    def _on_practice_vocab_card(self, req: dict[str, Any]) -> None:
        card = req.get("card") if isinstance(req, dict) and "card" in req else req
        continuous = bool(req.get("continuous", True)) if isinstance(req, dict) else True
        batch_mins = int(req.get("batch_minutes") or 0) if isinstance(req, dict) else 0
        if isinstance(card, dict) and card.get("id"):
            self._ensure_local_gate().show_challenge(
                allow_ahead=True,
                card=card,
                continuous=continuous,
                batch_minutes=batch_mins,
            )
        else:
            self._ensure_local_gate().show_challenge(
                allow_ahead=True,
                continuous=continuous,
                batch_minutes=batch_mins,
            )

    def closeEvent(self, event) -> None:
        self._poll.stop()
        if self._local_gate is not None:
            self._local_gate.close()
        self.coach.close()
        self.memory.close()
        super().closeEvent(event)


def launch_control_center(config: NavoxConfig, initial_tab: str = "") -> int:
    app = QApplication.instance() or QApplication([])
    if app.style().objectName().lower() != "fusion":
        app.setStyle("Fusion")
    win = NavoxControlWindow(config, initial_tab=initial_tab)
    win.show()
    return app.exec()
