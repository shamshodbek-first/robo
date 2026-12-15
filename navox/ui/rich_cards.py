"""Rich glassmorphic expandable cards (smooth circular timer rings, sources, images, weather, telemetry)."""

from __future__ import annotations

from datetime import datetime
import math
import shutil
import subprocess
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QFont,
    QGuiApplication,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from navox.ui.icons import make_icon


def _open_target(target: str) -> None:
    if not target:
        return
    if target.startswith(("http://", "https://")):
        QDesktopServices.openUrl(QUrl(target))
    elif shutil.which("xdg-open"):
        subprocess.Popen(["xdg-open", target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _rounded_pixmap(path: str, width: int, height: int, radius: int = 12) -> QPixmap | None:
    p = Path(path)
    if not p.exists():
        return None
    src = QPixmap(str(p))
    if src.isNull():
        return None
    scaled = src.scaled(
        width,
        height,
        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
        Qt.TransformationMode.SmoothTransformation,
    )
    cx = max(0, (scaled.width() - width) // 2)
    cy = max(0, (scaled.height() - height) // 2)
    cropped = scaled.copy(cx, cy, width, height)

    out = QPixmap(width, height)
    out.fill(Qt.GlobalColor.transparent)
    painter = QPainter(out)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    clip = QPainterPath()
    clip.addRoundedRect(0, 0, width, height, radius, radius)
    painter.setClipPath(clip)
    painter.drawPixmap(0, 0, cropped)
    painter.end()
    return out


def _format_mm_ss(seconds: float) -> str:
    total = max(0, int(math.ceil(seconds)))
    hrs, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


_CARD_ACCENTS: dict[str, tuple[str, str, str]] = {
    "neutral": ("rgba(15, 22, 38, 224)", "rgba(255, 255, 255, 28)", "rgba(148, 163, 184, 150)"),
    "amber": (
        "qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 rgba(28, 24, 22, 228), stop:1 rgba(15, 22, 38, 232))",
        "rgba(251, 191, 36, 72)",
        "#fbbf24",
    ),
    "emerald": (
        "qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 rgba(13, 30, 29, 228), stop:1 rgba(15, 22, 38, 232))",
        "rgba(52, 211, 153, 72)",
        "#34d399",
    ),
    "coral": (
        "qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 rgba(34, 20, 28, 228), stop:1 rgba(15, 22, 38, 232))",
        "rgba(251, 146, 60, 78)",
        "#fb923c",
    ),
    "sky": (
        "qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 rgba(14, 26, 44, 228), stop:1 rgba(15, 22, 38, 232))",
        "rgba(56, 189, 248, 72)",
        "#38bdf8",
    ),
    "orchid": (
        "qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 rgba(29, 20, 42, 228), stop:1 rgba(15, 22, 38, 232))",
        "rgba(232, 121, 249, 72)",
        "#e879f9",
    ),
    "indigo": (
        "qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 rgba(20, 24, 48, 228), stop:1 rgba(15, 22, 38, 232))",
        "rgba(129, 140, 248, 78)",
        "#818cf8",
    ),
}


class RichCardWidget(QFrame):
    """Unified Apple Spotlight obsidian-glass card with sleek semantic left accent bar."""

    def __init__(self, parent: QWidget | None = None, accent: str = "neutral") -> None:
        super().__init__(parent)
        bg, border, stripe = _CARD_ACCENTS.get(accent, _CARD_ACCENTS["neutral"])
        self.setStyleSheet(
            f"""
            RichCardWidget {{
                background: {bg};
                border: 1px solid {border};
                border-left: 3px solid {stripe};
                border-radius: 13px;
            }}
            QLabel {{
                color: #f1f5f9;
                font-family: 'Noto Sans', 'Inter', 'SF Pro Text', sans-serif;
                background: transparent;
                border: none;
            }}
            """
        )


class CircularTimerRing(QWidget):
    """Smooth 25 FPS Apple Watch-inspired glowing radial countdown dial."""

    def __init__(self, size: int = 76, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(size, size)
        self._fraction = 1.0
        self._text = "00:00"
        self._paused = False
        self._urgent = False

    def set_progress(self, fraction: float, text: str, paused: bool, urgent: bool = False) -> None:
        self._fraction = max(0.0, min(1.0, fraction))
        self._text = text
        self._paused = paused
        self._urgent = urgent
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = float(self.width()), float(self.height())
        pad = 7.0
        rect = QRectF(pad, pad, w - 2 * pad, h - 2 * pad)
        cx, cy = w / 2.0, h / 2.0

        # Inner warm-dark glass dial fill
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(22, 18, 28, 155))
        p.drawEllipse(rect)

        # Track ring
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(251, 146, 60, 42), 5.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawEllipse(rect)

        # Glowing semantic progress arc: urgent coral-crimson -> running emerald-gold-tangerine -> paused amber
        if self._fraction > 0.002:
            grad = QLinearGradient(0, 0, w, h)
            if self._paused:
                grad.setColorAt(0.0, QColor("#fde047"))
                grad.setColorAt(1.0, QColor("#f59e0b"))
                tip_col = QColor("#fef08a")
            elif self._urgent:
                grad.setColorAt(0.0, QColor("#fb7185"))
                grad.setColorAt(0.5, QColor("#f43f5e"))
                grad.setColorAt(1.0, QColor("#fbbf24"))
                tip_col = QColor("#fda4af")
            else:
                grad.setColorAt(0.0, QColor("#34d399"))
                grad.setColorAt(0.45, QColor("#fbbf24"))
                grad.setColorAt(1.0, QColor("#fb923c"))
                tip_col = QColor("#fde68a")
            p.setPen(QPen(grad, 5.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            span = int(-self._fraction * 360.0 * 16.0)
            p.drawArc(rect, 90 * 16, span)

            # Glowing tip orb
            ang = math.radians(90.0 - self._fraction * 360.0)
            r = (w - 2 * pad) / 2.0
            tx = cx + r * math.cos(ang)
            ty = cy - r * math.sin(ang)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(tip_col)
            p.drawEllipse(QPointF(tx, ty), 3.8, 3.8)

        # Crisp centered time readout
        p.setPen(QColor("#fef3c7" if self._paused else ("#ffe4e6" if self._urgent else "#f8fafc")))
        font = QFont("JetBrains Mono", 11 if len(self._text) <= 5 else 9, QFont.Weight.Bold)
        p.setFont(font)
        p.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._text)


class LiveTimersWidget(RichCardWidget):
    """Smoothly animating circular countdown timer card with warm coral/amber controls."""

    def __init__(
        self,
        get_timers_fn: Callable[[], list[dict]],
        on_toggle_pause: Callable[[int], None],
        on_cancel: Callable[[int], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent, accent="coral")
        self._get_timers_fn = get_timers_fn
        self._on_toggle_pause = on_toggle_pause
        self._on_cancel = on_cancel
        self._rings: dict[int, tuple[CircularTimerRing, QLabel, QPushButton]] = {}

        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(12, 10, 12, 10)
        self._lay.setSpacing(8)

        self._ticker = QTimer(self)
        self._ticker.setInterval(40)  # Smooth 25 FPS radial sweep
        self._ticker.timeout.connect(self.refresh)
        self.refresh()

    def set_animating(self, active: bool) -> None:
        if active and self._rings and self.isVisible():
            if not self._ticker.isActive():
                self._ticker.start()
        elif self._ticker.isActive():
            self._ticker.stop()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.set_animating(True)

    def hideEvent(self, event) -> None:
        self.set_animating(False)
        super().hideEvent(event)

    def _clear_layout(self) -> None:
        self._rings.clear()
        while self._lay.count():
            item = self._lay.takeAt(0)
            if item and item.widget():
                item.widget().deleteLater()
            elif item and item.layout():
                sub = item.layout()
                while sub.count():
                    child = sub.takeAt(0)
                    if child and child.widget():
                        child.widget().deleteLater()

    def refresh(self) -> None:
        timers = self._get_timers_fn()
        if not timers:
            if self._ticker.isActive():
                self._ticker.stop()
            if self._rings:
                self._clear_layout()
            self.setVisible(False)
            return

        self.setVisible(True)
        win = self.window()
        if (win is None or win.isVisible()) and not self._ticker.isActive():
            self._ticker.start()
        current_ids = [int(t["id"]) for t in timers]
        if set(current_ids) != set(self._rings.keys()):
            self._clear_layout()
            for t in timers:
                tid = int(t["id"])
                row = QHBoxLayout()
                row.setSpacing(10)

                ring = CircularTimerRing(size=72)
                info = QVBoxLayout()
                info.setSpacing(2)
                lbl = QLabel(t.get("label", "Timer"))
                lbl.setStyleSheet("font-size: 13px; font-weight: 700; color: #f8fafc;")
                sub = QLabel("Running")
                sub.setStyleSheet("font-size: 11px; color: #94a3b8;")
                info.addWidget(lbl)
                info.addWidget(sub)

                pause_btn = QPushButton()
                pause_btn.setIcon(make_icon("pause", "#fde68a", 14))
                pause_btn.setIconSize(QSize(14, 14))
                pause_btn.setFixedSize(32, 32)
                pause_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                pause_btn.setStyleSheet(
                    "QPushButton { background: rgba(251, 191, 36, 32); border: 1px solid rgba(251, 191, 36, 95); border-radius: 10px; }"
                    "QPushButton:hover { background: rgba(251, 191, 36, 72); }"
                )
                pause_btn.clicked.connect(lambda _c=False, i=tid: self._on_toggle_pause(i))

                cancel_btn = QPushButton()
                cancel_btn.setIcon(make_icon("close", "#fda4af", 14))
                cancel_btn.setIconSize(QSize(14, 14))
                cancel_btn.setFixedSize(32, 32)
                cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                cancel_btn.setStyleSheet(
                    "QPushButton { background: rgba(244, 63, 94, 34); border: 1px solid rgba(251, 113, 133, 95); border-radius: 10px; }"
                    "QPushButton:hover { background: rgba(244, 63, 94, 78); }"
                )
                cancel_btn.clicked.connect(lambda _c=False, i=tid: self._on_cancel(i))

                row.addWidget(ring)
                row.addLayout(info, 1)
                row.addWidget(pause_btn)
                row.addWidget(cancel_btn)
                self._lay.addLayout(row)
                self._rings[tid] = (ring, sub, pause_btn)

        for t in timers:
            tid = int(t["id"])
            rem = float(t["remaining_seconds"])
            dur = max(0.05, float(t["duration_seconds"]))
            paused = bool(t.get("paused"))
            urgent = (not paused) and rem <= 10.0
            ring, sub, pause_btn = self._rings[tid]
            ring.set_progress(rem / dur, _format_mm_ss(rem), paused, urgent=urgent)
            sub.setText("Paused" if paused else ("Almost done!" if urgent else "Counting down"))
            sub.setStyleSheet(
                f"font-size: 11px; font-weight: 600; color: {'#fde047' if paused else ('#fda4af' if urgent else '#6ee7b7')};"
            )
            pause_btn.setIcon(make_icon("play" if paused else "pause", "#34d399" if paused else "#fde68a", 14))


def build_sources_card(query: str, items: list[dict]) -> QWidget:
    card = RichCardWidget(accent="sky")
    lay = QVBoxLayout(card)
    lay.setContentsMargins(12, 10, 12, 10)
    lay.setSpacing(6)

    hdr = QLabel(f"Sources — {query}" if query else "Sources")
    hdr.setStyleSheet("font-size: 11px; font-weight: 700; color: #38bdf8; letter-spacing: 0.4px;")
    lay.addWidget(hdr)

    for item in items[:4]:
        url = item.get("url", "")
        domain = urlparse(url).netloc.replace("www.", "") or "web"
        title = item.get("title", url)
        snippet = item.get("snippet", "")

        btn = QPushButton(f"{domain}  •  {title[:46]}")
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setStyleSheet(
            """
            QPushButton {
                text-align: left;
                background-color: rgba(56, 189, 248, 22);
                color: #e0f2fe;
                border: 1px solid rgba(56, 189, 248, 52);
                border-radius: 10px;
                padding: 6px 9px;
                font-size: 11.5px;
                font-weight: 600;
            }
            QPushButton:hover {
                background-color: rgba(56, 189, 248, 48);
                border-color: rgba(125, 211, 252, 165);
            }
            """
        )
        btn.clicked.connect(lambda _checked=False, u=url: _open_target(u))
        lay.addWidget(btn)

        if snippet:
            sn = QLabel(snippet[:112] + ("..." if len(snippet) > 112 else ""))
            sn.setWordWrap(True)
            sn.setStyleSheet("font-size: 10.5px; color: #94a3b8; padding-left: 4px;")
            lay.addWidget(sn)

    return card


def build_images_card(query: str, items: list[dict]) -> QWidget:
    card = RichCardWidget(accent="orchid")
    lay = QVBoxLayout(card)
    lay.setContentsMargins(12, 10, 12, 10)
    lay.setSpacing(7)

    hdr_row = QHBoxLayout()
    hdr_row.setSpacing(6)
    hdr = QLabel(query or "Images")
    hdr.setStyleSheet("font-size: 11px; font-weight: 700; color: #f9a8d4;")
    hdr_row.addWidget(hdr)
    hdr_row.addStretch(1)

    first_local = str((items[0] if items else {}).get("local_path") or "")
    if first_local and Path(first_local).is_file():
        cp_img_btn = QPushButton("Copy Image")
        cp_img_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        cp_img_btn.setFixedHeight(22)
        cp_img_btn.setStyleSheet(
            "QPushButton { background: rgba(56,189,248,48); color: #e0f2fe; "
            "border: 1px solid rgba(125,211,252,130); border-radius: 8px; padding: 1px 9px; font-size: 10.5px; font-weight: 700; }"
            "QPushButton:hover { background: rgba(56,189,248,88); }"
        )

        def _copy_img(_checked: bool = False, fp: str = first_local, btn: QPushButton = cp_img_btn) -> None:
            from navox.core.apple_suite import copy_image_to_clipboard

            if not copy_image_to_clipboard(Path(fp)):
                cb = QGuiApplication.clipboard()
                pm = QPixmap(fp)
                if cb is not None and not pm.isNull():
                    cb.setPixmap(pm)
            btn.setText("Copied ✓")

        cp_img_btn.clicked.connect(_copy_img)
        hdr_row.addWidget(cp_img_btn)
    lay.addLayout(hdr_row)

    grid = QGridLayout()
    grid.setSpacing(6)
    cols = 1 if len(items) == 1 else 2
    thumb_w = 342 if len(items) == 1 else 166
    thumb_h = 172 if len(items) == 1 else 104

    for idx, item in enumerate(items[:4]):
        local_path = item.get("local_path", "")
        open_url = item.get("url") or local_path
        pix = _rounded_pixmap(local_path, thumb_w, thumb_h)
        if pix is None:
            continue
        img_btn = QPushButton()
        img_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        img_btn.setFixedSize(thumb_w, thumb_h)
        img_btn.setIcon(pix)
        img_btn.setIconSize(QSize(thumb_w, thumb_h))
        img_btn.setToolTip(item.get("title", "Open"))
        img_btn.setStyleSheet(
            "QPushButton { border: 1px solid rgba(255,255,255,35); border-radius: 12px; padding: 0; background: rgba(10,14,26,180); }"
            "QPushButton:hover { border-color: #38bdf8; }"
        )
        img_btn.clicked.connect(lambda _c=False, t=open_url: _open_target(t))
        grid.addWidget(img_btn, idx // cols, idx % cols)

    lay.addLayout(grid)
    return card


def build_weather_card(data: dict) -> QWidget:
    card = RichCardWidget(accent="amber")
    row = QHBoxLayout(card)
    row.setContentsMargins(15, 13, 15, 13)
    row.setSpacing(14)

    temp = QLabel(f"{data.get('temp_c', '?')}°C")
    temp.setMinimumWidth(68)
    temp.setAlignment(Qt.AlignmentFlag.AlignCenter)
    temp.setStyleSheet(
        "font-size: 26px; font-weight: 800; color: #fde047; "
        "background: rgba(251, 191, 36, 26); border: 1px solid rgba(251, 191, 36, 85); "
        "border-radius: 12px; padding: 4px 10px;"
    )

    info = QVBoxLayout()
    info.setSpacing(5)
    city = QLabel(f"{data.get('city', '')}  •  {data.get('condition', '')}")
    city.setStyleSheet("font-size: 13px; font-weight: 700; color: #fef3c7;")
    meta_row = QHBoxLayout()
    meta_row.setSpacing(6)
    for pill_txt, fg, bg in (
        (f"Feels {data.get('feels_like_c', '?')}°C", "#fde68a", "rgba(251, 191, 36, 24)"),
        (f"Humidity {data.get('humidity_pct', '?')}%", "#7dd3fc", "rgba(56, 189, 248, 24)"),
        (f"Wind {data.get('wind_kmph', '?')} km/h", "#6ee7b7", "rgba(52, 211, 153, 24)"),
    ):
        pill = QLabel(pill_txt)
        pill.setStyleSheet(
            f"font-size: 10.5px; font-weight: 600; color: {fg}; background: {bg}; "
            "border-radius: 7px; padding: 2px 7px;"
        )
        meta_row.addWidget(pill)
    meta_row.addStretch(1)
    info.addWidget(city)
    info.addLayout(meta_row)

    row.addWidget(temp)
    row.addLayout(info, 1)
    return card


def build_telemetry_card(status: dict) -> QWidget:
    card = RichCardWidget(accent="emerald")
    lay = QVBoxLayout(card)
    lay.setContentsMargins(13, 11, 13, 11)
    lay.setSpacing(6)

    hdr_parts = [str(status.get("os", "Linux")), str(status.get("desktop", "KDE"))]
    if status.get("cpu_temp_c"):
        hdr_parts.append(f"{float(status['cpu_temp_c']):.0f}°C")
    if status.get("disk_free_gb") is not None:
        hdr_parts.append(f"{status['disk_free_gb']} GB free")
    hdr = QLabel("  •  ".join(hdr_parts))
    hdr.setStyleSheet("font-size: 11px; font-weight: 700; color: #34d399;")
    lay.addWidget(hdr)

    cpu = float(status.get("cpu_percent") or 0)
    ram = float(status.get("ram_percent") or 0)
    cpu_col = "#f43f5e" if cpu >= 85 else ("#fbbf24" if cpu >= 60 else "#38bdf8")
    ram_col = "#f43f5e" if ram >= 85 else ("#fb923c" if ram >= 65 else "#a78bfa")
    metrics = [
        ("CPU", cpu, cpu_col),
        ("RAM", ram, ram_col),
    ]
    if status.get("battery_percent") is not None:
        bat = float(status["battery_percent"])
        bat_col = "#f43f5e" if bat <= 20 else ("#fbbf24" if bat <= 45 else "#34d399")
        metrics.append(("Battery", bat, bat_col))

    for label, val, color in metrics:
        row = QHBoxLayout()
        lbl = QLabel(f"{label}: {val:.0f}%")
        lbl.setFixedWidth(92)
        lbl.setStyleSheet("font-size: 11px; color: #cbd5e1;")
        bar = QProgressBar()
        bar.setRange(0, 100)
        bar.setValue(int(max(0, min(100, val))))
        bar.setTextVisible(False)
        bar.setFixedHeight(6)
        bar.setStyleSheet(
            f"QProgressBar {{ background: rgba(255,255,255,18); border-radius: 3px; }}"
            f"QProgressBar::chunk {{ background: {color}; border-radius: 3px; }}"
        )
        row.addWidget(lbl)
        row.addWidget(bar, 1)
        lay.addLayout(row)

    return card


def build_clock_card(data: dict) -> QWidget:
    """macOS Spotlight / Widget-grade digital clock card with live second ticker."""

    class _ClockCard(RichCardWidget):
        def __init__(self, payload: dict) -> None:
            super().__init__(accent="sky")
            self._tz_name = str(payload.get("timezone") or "")
            row = QHBoxLayout(self)
            row.setContentsMargins(15, 11, 15, 11)
            row.setSpacing(14)

            left = QVBoxLayout()
            left.setSpacing(1)
            time_row = QHBoxLayout()
            time_row.setSpacing(4)
            self._hm_lbl = QLabel(payload.get("time_hm", "--:--"))
            self._hm_lbl.setStyleSheet(
                "font-size: 32px; font-weight: 800; color: #f8fafc; letter-spacing: -0.5px;"
            )
            self._sec_lbl = QLabel(f":{payload.get('seconds', '00')}")
            self._sec_lbl.setStyleSheet("font-size: 13px; font-weight: 700; color: #7dd3fc; padding-top: 10px;")
            time_row.addWidget(self._hm_lbl)
            time_row.addWidget(self._sec_lbl, 0, Qt.AlignmentFlag.AlignTop)
            time_row.addStretch(1)
            left.addLayout(time_row)

            right = QVBoxLayout()
            right.setSpacing(3)
            city = payload.get("city", "Local")
            utc_off = payload.get("utc_offset", "")
            self._city_lbl = QLabel(f"{city}  •  {utc_off}".strip(" •"))
            self._city_lbl.setStyleSheet("font-size: 12.5px; font-weight: 700; color: #bae6fd;")
            self._date_lbl = QLabel(f"{payload.get('weekday', '')}, {payload.get('date_str', '')}".strip(", "))
            self._date_lbl.setStyleSheet("font-size: 11px; color: #cbd5e1;")
            right.addWidget(self._city_lbl)
            right.addWidget(self._date_lbl)

            row.addLayout(left)
            row.addLayout(right, 1)

            self._ticker = QTimer(self)
            self._ticker.setInterval(1000)
            self._ticker.timeout.connect(self._tick)
            self._ticker.start()

        def _tick(self) -> None:
            try:
                tz = ZoneInfo(self._tz_name) if self._tz_name and "/" in self._tz_name else None
                now = datetime.now(tz) if tz is not None else datetime.now().astimezone()
                self._hm_lbl.setText(now.strftime("%H:%M"))
                self._sec_lbl.setText(f":{now.strftime('%S')}")
                self._date_lbl.setText(f"{now.strftime('%A')}, {now.strftime('%d %b %Y')}")
            except Exception:
                pass

        def hideEvent(self, event) -> None:
            self._ticker.stop()
            super().hideEvent(event)

    return _ClockCard(data)


def _accent_for_category(cat_text: str) -> tuple[str, str]:
    up = (cat_text or "").upper()
    if any(k in up for k in ("CURRENCY", "WEATHER", "FINANCE", "MATH", "CALC")):
        return "amber", "#fbbf24"
    if any(k in up for k in ("TIMER", "REMIND", "ALERT", "FOCUS")):
        return "coral", "#fb923c"
    if any(k in up for k in ("SYSTEM", "MEDIA", "SPOTIFY", "WIFI", "BATTERY", "DEVICE", "UNIT")):
        return "emerald", "#34d399"
    if any(k in up for k in ("WRIT", "COMPOSE", "IMAGE", "PROOFREAD", "SUMMARY", "TRANSLATE")):
        return "orchid", "#e879f9"
    return "sky", "#38bdf8"


def build_spotlight_hero_card(data: dict, on_replace: Callable[[str], None] | None = None) -> QWidget:
    """macOS Spotlight hero card for currency, calculator, translations, Writing Tools Replace, and insights."""
    cat_str = str(data.get("category") or "NAVOX INSIGHT").upper()
    accent_name, cat_hex = _accent_for_category(cat_str)
    card = RichCardWidget(accent=accent_name)
    lay = QVBoxLayout(card)
    lay.setContentsMargins(14, 11, 14, 11)
    lay.setSpacing(5)

    hdr_row = QHBoxLayout()
    hdr_row.setSpacing(6)
    cat = QLabel(cat_str)
    cat.setStyleSheet(f"font-size: 10px; font-weight: 800; letter-spacing: 1.1px; color: {cat_hex};")
    hdr_row.addWidget(cat)
    hdr_row.addStretch(1)

    main_val = str(data.get("main_value") or "").strip()
    replace_txt = str(data.get("replace_text") or "").strip()
    orig_txt = str(data.get("original_text") or "").strip()
    if replace_txt and on_replace is not None:
        rep_label = "Insert" if not orig_txt else "Replace"
        rep_btn = QPushButton(rep_label)
        rep_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        rep_btn.setFixedHeight(22)
        rep_btn.setStyleSheet(
            "QPushButton { background: rgba(56,189,248,55); color: #e0f2fe; "
            "border: 1px solid rgba(125,211,252,155); border-radius: 9px; "
            "padding: 1px 9px; font-size: 10px; font-weight: 700; }"
            "QPushButton:hover { background: rgba(56,189,248,95); }"
        )
        state = {"replaced": False}

        def _do_replace() -> None:
            if not state["replaced"]:
                state["replaced"] = True
                on_replace(replace_txt)
                if orig_txt:
                    rep_btn.setText("Undo")
            elif orig_txt:
                state["replaced"] = False
                on_replace(orig_txt)
                rep_btn.setText(rep_label)

        rep_btn.clicked.connect(_do_replace)
        hdr_row.addWidget(rep_btn)

    if main_val:
        copy_btn = QPushButton("Copy")
        copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        copy_btn.setFixedHeight(22)
        copy_btn.setStyleSheet(
            "QPushButton { background: rgba(255,255,255,18); color: #bae6fd; "
            "border: 1px solid rgba(255,255,255,40); border-radius: 9px; "
            "padding: 1px 8px; font-size: 10px; font-weight: 700; }"
            "QPushButton:hover { background: rgba(56,189,248,55); }"
        )

        def _do_copy(_checked: bool = False, txt: str = main_val, btn: QPushButton = copy_btn) -> None:
            cb = QGuiApplication.clipboard()
            if cb is not None:
                cb.setText(txt)
            btn.setText("Copied")

        copy_btn.clicked.connect(_do_copy)
        hdr_row.addWidget(copy_btn)
    lay.addLayout(hdr_row)

    title = str(data.get("title") or "").strip()
    if title:
        t_lbl = QLabel(title)
        t_lbl.setWordWrap(True)
        t_lbl.setStyleSheet("font-size: 12.5px; font-weight: 600; color: #e2e8f0;")
        lay.addWidget(t_lbl)

    if main_val:
        hero = QLabel(main_val)
        hero.setWordWrap(True)
        hero.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        if len(main_val) <= 30:
            hero.setStyleSheet("font-size: 23px; font-weight: 800; color: #ffffff; letter-spacing: -0.3px;")
        else:
            hero.setStyleSheet("font-size: 14px; font-weight: 500; color: #f8fafc; line-height: 1.45;")
        lay.addWidget(hero)

    sub = str(data.get("subtitle") or "").strip()
    if sub:
        sub_lbl = QLabel(sub)
        sub_lbl.setWordWrap(True)
        sub_lbl.setStyleSheet("font-size: 12px; color: #cbd5e1;")
        lay.addWidget(sub_lbl)

    details = data.get("details") or []
    for line in details[:5]:
        d_lbl = QLabel(f"• {line}")
        d_lbl.setWordWrap(True)
        d_lbl.setStyleSheet("font-size: 12.5px; color: #f1f5f9; padding-left: 4px; line-height: 1.4;")
        lay.addWidget(d_lbl)

    action_url = str(data.get("action_url") or "").strip()
    if action_url:
        open_btn = QPushButton("Open")
        open_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        open_btn.setFixedHeight(25)
        open_btn.clicked.connect(lambda _c=False, u=action_url: _open_target(u))
        lay.addWidget(open_btn, 0, Qt.AlignmentFlag.AlignLeft)

    return card


def _format_due_badge(item: dict) -> tuple[str, bool]:
    rem_sec = item.get("remaining_seconds")
    short_t = str(item.get("due_short") or str(item.get("due_at", ""))[-8:-3] or "")
    if rem_sec is None:
        return short_t, False
    sec = float(rem_sec)
    if sec <= 0:
        return f"Overdue ({short_t})", True
    mins = int(round(sec / 60.0))
    if mins < 1:
        return f"in {int(max(1, sec))}s · {short_t}", False
    if mins < 60:
        return f"in {mins}m · {short_t}", False
    hrs, rm = divmod(mins, 60)
    return f"in {hrs}h {rm}m · {short_t}", False


def build_reminders_card(
    reminders: list[dict],
    highlight_id: int | None = None,
    on_done: Callable[[int], None] | None = None,
    on_snooze: Callable[[int, float], None] | None = None,
    on_delete: Callable[[int], None] | None = None,
) -> QWidget:
    """Interactive obsidian-indigo Reminders management card with Done, +10m Snooze, and Delete buttons."""
    card = RichCardWidget(accent="indigo")
    lay = QVBoxLayout(card)
    lay.setContentsMargins(14, 11, 14, 11)
    lay.setSpacing(7)

    hdr_row = QHBoxLayout()
    hdr = QLabel(f"REMINDERS  •  {len(reminders)} PENDING" if reminders else "REMINDERS  •  CLEAR")
    hdr.setStyleSheet("font-size: 10px; font-weight: 800; letter-spacing: 1.1px; color: #a5b4fc;")
    hdr_row.addWidget(hdr)
    hdr_row.addStretch(1)
    lay.addLayout(hdr_row)

    if not reminders:
        empty = QLabel("No active reminders scheduled.")
        empty.setStyleSheet("font-size: 12.5px; color: #94a3b8; padding: 2px 0;")
        lay.addWidget(empty)
        return card

    for item in reminders[:6]:
        rid = int(item.get("id") or 0)
        is_hi = highlight_id is not None and rid == int(highlight_id)
        row_box = QFrame()
        row_box.setStyleSheet(
            f"QFrame {{ background: {'rgba(99, 102, 241, 34)' if is_hi else 'rgba(255, 255, 255, 10)'}; "
            f"border: 1px solid {'rgba(165, 180, 252, 95)' if is_hi else 'rgba(255, 255, 255, 20)'}; "
            "border-radius: 10px; }"
        )
        r_lay = QHBoxLayout(row_box)
        r_lay.setContentsMargins(10, 7, 8, 7)
        r_lay.setSpacing(8)

        info_col = QVBoxLayout()
        info_col.setSpacing(2)
        msg_lbl = QLabel(str(item.get("message") or "Reminder"))
        msg_lbl.setWordWrap(True)
        msg_lbl.setStyleSheet("font-size: 12.5px; font-weight: 700; color: #f8fafc; background: transparent; border: none;")
        badge_txt, is_overdue = _format_due_badge(item)
        due_lbl = QLabel(badge_txt)
        due_lbl.setStyleSheet(
            f"font-size: 10.5px; font-weight: 600; color: {'#fda4af' if is_overdue else '#a5b4fc'}; "
            "background: transparent; border: none;"
        )
        info_col.addWidget(msg_lbl)
        info_col.addWidget(due_lbl)
        r_lay.addLayout(info_col, 1)

        def _make_pill(text: str, tip: str, fg: str, bg: str, bd: str) -> QPushButton:
            b = QPushButton(text)
            b.setToolTip(tip)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFixedHeight(24)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setStyleSheet(
                f"QPushButton {{ background: {bg}; color: {fg}; border: 1px solid {bd}; "
                "border-radius: 8px; padding: 1px 7px; font-size: 10px; font-weight: 700; }"
            )
            return b

        if on_done is not None:
            done_btn = _make_pill("✓", "Mark completed", "#6ee7b7", "rgba(16, 185, 129, 34)", "rgba(52, 211, 153, 95)")
            done_btn.clicked.connect(lambda _c=False, i=rid, rb=row_box: (rb.hide(), on_done(i)))
            r_lay.addWidget(done_btn)

        if on_snooze is not None:
            snz_btn = _make_pill("+10m", "Snooze 10 minutes", "#fde68a", "rgba(245, 158, 11, 30)", "rgba(251, 191, 36, 90)")
            snz_btn.clicked.connect(lambda _c=False, i=rid: on_snooze(i, 600.0))
            r_lay.addWidget(snz_btn)

        if on_delete is not None:
            del_btn = _make_pill("✕", "Delete reminder", "#fda4af", "rgba(244, 63, 94, 30)", "rgba(251, 113, 133, 90)")
            del_btn.clicked.connect(lambda _c=False, i=rid, rb=row_box: (rb.hide(), on_delete(i)))
            r_lay.addWidget(del_btn)

        lay.addWidget(row_box)

    return card
