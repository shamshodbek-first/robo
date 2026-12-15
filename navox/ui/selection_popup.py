"""Non-focus-stealing Apple Intelligence single-button -> expandable selection pill + KWin Wayland cursor tracker."""

from __future__ import annotations

from pathlib import Path
import re
import tempfile
import threading
import time
from typing import Any, Callable

from PySide6.QtCore import ClassInfo, QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal, Slot
from PySide6.QtDBus import QDBusConnection, QDBusInterface, QDBusVariant
from PySide6.QtGui import QColor, QCursor, QGuiApplication, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from navox.core.native_bridge import (
    ANCHOR_LEFT,
    ANCHOR_TOP,
    KB_NONE,
    KB_ON_DEMAND,
    LAYER_OVERLAY,
    configure_layer_window,
    find_atspi_caret_native,
    is_wayland_session,
    move_layer_window,
    set_layer_blur,
    set_layer_keyboard,
)
from navox.ui.icons import make_icon


def _paint_inline_glass(p: QPainter, rect: QRectF, radius: float, purple_accent: bool = False) -> None:
    """Render macOS Liquid Glass floating shadow, frosted obsidian backdrop, specular sheen, and hairline rim."""
    path = QPainterPath()
    path.addRoundedRect(rect, radius, radius)

    p.setBrush(Qt.BrushStyle.NoBrush)
    for spread, alpha in ((4.0, 22), (2.0, 34)):
        s_rect = rect.adjusted(-spread, -spread + 1.0, spread, spread + 2.0)
        p.setPen(QPen(QColor(4, 8, 20, alpha), spread))
        p.drawRoundedRect(s_rect, radius + spread, radius + spread)

    p.save()
    p.setClipPath(path)
    frosted = is_wayland_session()
    a0, a1 = (172, 182) if frosted else (238, 244)
    glass = QLinearGradient(rect.topLeft(), rect.bottomRight())
    glass.setColorAt(0.0, QColor(22, 29, 46, a0))
    glass.setColorAt(1.0, QColor(12, 17, 31, a1))
    p.fillPath(path, glass)

    sheen = QLinearGradient(rect.topLeft(), QPointF(rect.left(), rect.top() + rect.height() * 0.45))
    sheen.setColorAt(0.0, QColor(255, 255, 255, 32 if frosted else 22))
    sheen.setColorAt(0.5, QColor(255, 255, 255, 8))
    sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
    p.fillPath(path, sheen)
    p.restore()

    rim = QLinearGradient(rect.topLeft(), rect.bottomRight())
    if purple_accent:
        rim.setColorAt(0.0, QColor(192, 132, 252, 205))
        rim.setColorAt(0.5, QColor(125, 211, 252, 170))
        rim.setColorAt(1.0, QColor(255, 255, 255, 110))
    else:
        rim.setColorAt(0.0, QColor(125, 211, 252, 195))
        rim.setColorAt(0.5, QColor(192, 132, 252, 155))
        rim.setColorAt(1.0, QColor(255, 255, 255, 110))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(rim, 1.25))
    p.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), max(2.0, radius - 0.5), max(2.0, radius - 0.5))

    inner = QLinearGradient(rect.topLeft(), rect.bottomRight())
    inner.setColorAt(0.0, QColor(255, 255, 255, 72 if frosted else 52))
    inner.setColorAt(0.5, QColor(255, 255, 255, 18))
    inner.setColorAt(1.0, QColor(255, 255, 255, 42))
    p.setPen(QPen(inner, 0.85))
    p.drawRoundedRect(rect.adjusted(1.6, 1.6, -1.6, -1.6), max(2.0, radius - 1.6), max(2.0, radius - 1.6))


@ClassInfo({"D-Bus Interface": "ai.navox.Cursor"})
class WaylandCursorTracker(QObject):
    """Tracks live global Wayland cursor (x, y) and active external window via persistent + queued KWin D-Bus."""

    active_window_changed = Signal(str, str)

    _LIVE_BRIDGE_SCRIPT = (
        "var lastPush = 0;\n"
        "function navoxPushState() {\n"
        "    var w = workspace.activeWindow;\n"
        "    var wid = w ? String(w.internalId) : '';\n"
        "    var wcls = w ? String(w.resourceClass || '') : '';\n"
        "    var g = (w && w.frameGeometry) ? w.frameGeometry : null;\n"
        "    var wx = g ? Math.round(g.x) : 0, wy = g ? Math.round(g.y) : 0;\n"
        "    var ww = g ? Math.round(g.width) : 0, wh = g ? Math.round(g.height) : 0;\n"
        '    callDBus("ai.navox.Hud", "/Cursor", "ai.navox.Cursor", "LiveState", '
        "Math.round(workspace.cursorPos.x), Math.round(workspace.cursorPos.y), wid, wcls, wx, wy, ww, wh);\n"
        "}\n"
        "workspace.cursorPosChanged.connect(function() {\n"
        "    var now = Date.now();\n"
        "    if (now - lastPush < 12) return;\n"
        "    lastPush = now;\n"
        "    navoxPushState();\n"
        "});\n"
        "if (workspace.windowActivated) {\n"
        "    workspace.windowActivated.connect(function() { navoxPushState(); });\n"
        "}\n"
        "navoxPushState();\n"
    )

    _REPORT_REQ_SCRIPT_TMPL = (
        "var w = workspace.activeWindow;\n"
        "var wid = w ? String(w.internalId) : '';\n"
        "var wcls = w ? String(w.resourceClass || '') : '';\n"
        "var g = (w && w.frameGeometry) ? w.frameGeometry : null;\n"
        "var wx = g ? Math.round(g.x) : 0, wy = g ? Math.round(g.y) : 0;\n"
        "var ww = g ? Math.round(g.width) : 0, wh = g ? Math.round(g.height) : 0;\n"
        'callDBus("ai.navox.Hud", "/Cursor", "ai.navox.Cursor", "ReportReq", __REQ_ID__, '
        "Math.round(workspace.cursorPos.x), Math.round(workspace.cursorPos.y), wid, wcls, wx, wy, ww, wh);\n"
    )

    def __init__(self, parent: QWidget | None = None, register_dbus: bool = True) -> None:
        super().__init__(parent)
        self._req_seq = 0
        self._pending: dict[int, tuple[Callable[[QPoint], None], QTimer]] = {}
        self._registered = False
        self._bridge_started = False
        self.live_cursor_pos: QPoint = QCursor.pos()
        self.last_live_at: float = 0.0
        self.last_active_win_id: str = ""
        self.last_active_win_cls: str = ""
        self.last_external_win_id: str = ""
        self.last_external_win_cls: str = ""
        self.last_external_win_rect: QRect = QRect()
        self._bridge_path = Path(tempfile.gettempdir()) / "navox_live_bridge.js"
        self._script_dir = Path(tempfile.gettempdir())
        self._kwin = None

        if register_dbus:
            bus = QDBusConnection.sessionBus()
            if bus.isConnected():
                bus.registerService("ai.navox.Hud")
                self._registered = bool(
                    bus.registerObject("/Cursor", self, QDBusConnection.RegisterOption.ExportAllSlots)
                )
            self._kwin = (
                QDBusInterface("org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", bus, self)
                if self._registered
                else None
            )

    def _update_state(
        self,
        x: int,
        y: int,
        win_id: str = "",
        win_cls: str = "",
        wx: int = 0,
        wy: int = 0,
        ww: int = 0,
        wh: int = 0,
    ) -> QPoint:
        prev_wid = self.last_active_win_id
        pt = QPoint(int(x), int(y))
        self.live_cursor_pos = pt
        self.last_live_at = time.monotonic()
        self.last_active_win_id = win_id
        self.last_active_win_cls = win_cls
        cls_low = (win_cls or "").lower()
        if win_id and "navox" not in cls_low and "main.py" not in cls_low:
            self.last_external_win_id = win_id
            self.last_external_win_cls = win_cls
            if ww > 0 and wh > 0:
                self.last_external_win_rect = QRect(int(wx), int(wy), int(ww), int(wh))
        if win_id and win_id != prev_wid:
            self.active_window_changed.emit(win_id, win_cls)
        return pt

    @Slot(int, int, str, str, int, int, int, int)
    def LiveState(
        self,
        x: int,
        y: int,
        win_id: str = "",
        win_cls: str = "",
        wx: int = 0,
        wy: int = 0,
        ww: int = 0,
        wh: int = 0,
    ) -> None:
        self._update_state(x, y, win_id, win_cls, wx, wy, ww, wh)

    @Slot(int, int, str, str, int, int, int, int)
    def Report(
        self,
        x: int,
        y: int,
        win_id: str = "",
        win_cls: str = "",
        wx: int = 0,
        wy: int = 0,
        ww: int = 0,
        wh: int = 0,
    ) -> None:
        pt = self._update_state(x, y, win_id, win_cls, wx, wy, ww, wh)
        if self._pending:
            oldest_id = next(iter(self._pending))
            cb, tmr = self._pending.pop(oldest_id)
            tmr.stop()
            tmr.deleteLater()
            cb(pt)

    @Slot(int, int, int, str, str, int, int, int, int)
    def ReportReq(
        self,
        req_id: int,
        x: int,
        y: int,
        win_id: str = "",
        win_cls: str = "",
        wx: int = 0,
        wy: int = 0,
        ww: int = 0,
        wh: int = 0,
    ) -> None:
        pt = self._update_state(x, y, win_id, win_cls, wx, wy, ww, wh)
        item = self._pending.pop(int(req_id), None)
        if item is not None:
            cb, tmr = item
            tmr.stop()
            tmr.deleteLater()
            cb(pt)

    def _on_req_timeout(self, req_id: int) -> None:
        item = self._pending.pop(int(req_id), None)
        if item is None:
            return
        cb, tmr = item
        tmr.deleteLater()
        fallback = self.live_cursor_pos if (time.monotonic() - self.last_live_at) <= 2.5 else QCursor.pos()
        cb(fallback)

    def _enable_a11y_bridge(self) -> None:
        """Turn on AT-SPI accessibility tree (without screen reader) so GTK/Qt/Firefox/Telegram expose caret coords."""
        try:
            bus = QDBusConnection.sessionBus()
            if not bus.isConnected():
                return
            a11y = QDBusInterface("org.a11y.Bus", "/org/a11y/bus", "org.freedesktop.DBus.Properties", bus, self)
            if a11y.isValid():
                a11y.call("Set", "org.a11y.Status", "IsEnabled", QDBusVariant(True))
        except Exception:
            pass

    def start_live_bridge(self) -> None:
        """Install persistent KWin cursorPosChanged + windowActivated bridge for low-latency global tracking."""
        self._enable_a11y_bridge()
        if not self._registered or self._kwin is None or not self._kwin.isValid():
            return
        try:
            if self._bridge_started:
                chk = self._kwin.call("isScriptLoaded", "navox_live_bridge")
                args = chk.arguments() if chk is not None else []
                if args and bool(args[0]):
                    return
                self._bridge_started = False
            self._bridge_path.write_text(self._LIVE_BRIDGE_SCRIPT, encoding="utf-8")
            self._kwin.call("unloadScript", "navox_live_bridge")
            load_rep = self._kwin.call("loadScript", str(self._bridge_path), "navox_live_bridge")
            self._kwin.call("start")
            loaded_chk = self._kwin.call("isScriptLoaded", "navox_live_bridge")
            l_args = loaded_chk.arguments() if loaded_chk is not None else []
            r_args = load_rep.arguments() if load_rep is not None else []
            self._bridge_started = bool((l_args and l_args[0]) or (r_args and int(r_args[0]) >= 0))
        except Exception:
            self._bridge_started = False

    def stop(self) -> None:
        for req_id in list(self._pending):
            _cb, tmr = self._pending.pop(req_id)
            tmr.stop()
            tmr.deleteLater()
        if self._bridge_started and self._kwin is not None:
            try:
                self._kwin.call("unloadScript", "navox_live_bridge")
            except Exception:
                pass
            self._bridge_started = False

    def fetch_cursor_pos(self, callback: Callable[[QPoint], None]) -> None:
        """Invoke callback(QPoint) with exact Wayland cursor position without dropping concurrent requests."""
        if not self._registered or self._kwin is None or not self._kwin.isValid():
            fallback = self.live_cursor_pos if (time.monotonic() - self.last_live_at) <= 2.5 else QCursor.pos()
            callback(fallback)
            return
        if not self._bridge_started or (self.last_live_at > 0.0 and (time.monotonic() - self.last_live_at) > 8.0):
            self.start_live_bridge()
        self._req_seq += 1
        req_id = self._req_seq
        slot = req_id & 3
        script_name = f"navox_cur_{slot}"
        script_path = self._script_dir / f"navox_cursor_probe_{slot}.js"
        tmr = QTimer(self)
        tmr.setSingleShot(True)
        tmr.setInterval(140)
        tmr.timeout.connect(lambda rid=req_id: self._on_req_timeout(rid))
        self._pending[req_id] = (callback, tmr)
        tmr.start()
        try:
            script_path.write_text(
                self._REPORT_REQ_SCRIPT_TMPL.replace("__REQ_ID__", str(req_id)),
                encoding="utf-8",
            )
            self._kwin.call("unloadScript", script_name)
            self._kwin.call("loadScript", str(script_path), script_name)
            self._kwin.call("start")
            self._kwin.call("unloadScript", script_name)
        except Exception:
            item = self._pending.pop(req_id, None)
            if item is not None:
                cb, t = item
                t.stop()
                t.deleteLater()
                fallback = self.live_cursor_pos if (time.monotonic() - self.last_live_at) <= 2.5 else QCursor.pos()
                cb(fallback)


def find_atspi_caret_pos(active_win_cls: str = "") -> QPoint | None:
    """Fast C++ libatspi2 text-caret screen locator with PyGObject fallback."""
    native_pt = find_atspi_caret_native(active_win_cls)
    if native_pt is not None:
        return QPoint(native_pt[0], native_pt[1])
    try:
        import gi

        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi

        desktop = Atspi.get_desktop(0)
        if desktop is None:
            return None
        caret_roles = {
            Atspi.Role.TEXT,
            Atspi.Role.ENTRY,
            Atspi.Role.DOCUMENT_TEXT,
            Atspi.Role.DOCUMENT_WEB,
            Atspi.Role.PARAGRAPH,
            Atspi.Role.TERMINAL,
        }
        raw_tokens = [t for t in re.split(r"[\s._-]+", (active_win_cls or "").lower()) if len(t) >= 3]
        generic_prefixes = {"org", "com", "net", "io", "desktop", "kde", "app", "gnu", "gtk"}
        cls_tokens = [t for t in raw_tokens if t not in generic_prefixes] or raw_tokens
        skip_apps = {"navox", "plasmashell", "kwin", "gmenudbusmenuproxy", "xembedsniproxy", "kaccess"}
        matched_apps = []
        other_apps = []
        n_apps = desktop.get_child_count()
        for i in range(n_apps):
            app_node = desktop.get_child_at_index(i)
            if app_node is None:
                continue
            aname = (app_node.get_name() or "").lower()
            if "navox" in aname:
                continue
            if cls_tokens and any(tok in aname for tok in cls_tokens):
                matched_apps.append(app_node)
            elif aname not in skip_apps:
                other_apps.append(app_node)
        search_roots = matched_apps if matched_apps else other_apps

        queue = list(search_roots)
        visited = 0
        editable_fallback: QPoint | None = None
        while queue and visited < 520:
            node = queue.pop(0)
            visited += 1
            if node is None:
                continue
            try:
                st = node.get_state_set()
                if st is not None and node not in search_roots and not st.contains(Atspi.StateType.SHOWING):
                    continue
                is_focused = st is not None and st.contains(Atspi.StateType.FOCUSED)
                is_editable = st is not None and st.contains(Atspi.StateType.EDITABLE)
                role = node.get_role()
                if is_focused and (is_editable or role in caret_roles):
                    ti = node.get_text_iface()
                    if ti is not None:
                        off = max(0, int(ti.get_caret_offset()))
                        ext = ti.get_character_extents(off, Atspi.CoordType.SCREEN)
                        if ext and ext.height > 0 and (ext.x > 0 or ext.y > 0):
                            return QPoint(int(ext.x + max(0, ext.width)), int(ext.y + ext.height // 2))
                    ci = node.get_component_iface()
                    if ci is not None:
                        box = ci.get_extents(Atspi.CoordType.SCREEN)
                        if box and box.width > 10 and box.height > 8 and (box.x > 0 or box.y > 0):
                            y_mid = int(box.y + min(box.height // 2, max(14, box.height - 18)))
                            return QPoint(int(box.x + min(48, box.width // 4)), y_mid)
                elif editable_fallback is None and is_editable and role in caret_roles:
                    ci = node.get_component_iface()
                    if ci is not None:
                        box = ci.get_extents(Atspi.CoordType.SCREEN)
                        if box and 16 <= box.height <= 260 and box.width >= 120 and (box.x > 0 or box.y > 0):
                            y_row = int(box.y + (box.height - 18 if box.height > 60 else box.height // 2))
                            editable_fallback = QPoint(int(box.x + min(40, box.width // 6)), y_row)
                n_ch = min(node.get_child_count(), 48)
                for idx in range(n_ch):
                    ch = node.get_child_at_index(idx)
                    if ch is not None:
                        queue.append(ch)
            except Exception:
                continue
        if editable_fallback is not None:
            return editable_fallback
    except Exception:
        return None
    return None


def resolve_compose_anchor(
    caret_pos: QPoint | None,
    click_pos: QPoint | None,
    click_win_id: str,
    current_win_id: str,
    win_rect: QRect | None,
    mouse_pos: QPoint,
    allow_mouse_fallback: bool = False,
) -> QPoint | None:
    """Place Compose beside exact caret, recent click, or active window's typing zone."""
    if caret_pos is not None and (caret_pos.x() > 0 or caret_pos.y() > 0):
        return caret_pos
    valid_rect = win_rect is not None and not win_rect.isEmpty()
    if (
        click_pos is not None
        and click_win_id
        and click_win_id == current_win_id
        and (not valid_rect or win_rect.contains(click_pos))
    ):
        return click_pos
    if allow_mouse_fallback:
        if mouse_pos.x() > 0 or mouse_pos.y() > 0:
            return mouse_pos
        if valid_rect:
            return QPoint(win_rect.center().x(), max(win_rect.top() + 80, win_rect.bottom() - 88))
    return None


_URL_CTX_RE = re.compile(r"(?:https?://|www\.)\S+", re.I)
_REMIND_CTX_RE = re.compile(
    r"(\b\d{1,2}:\d{2}\b|\b(?:tomorrow|today|ertaga|bugun|soat|meeting|uchrashuv|deadline|eslat)\b)",
    re.I,
)
_CODE_CTX_RE = re.compile(
    r"(Traceback|SyntaxError|TypeError|Exception|Error:|def\s+\w+|class\s+\w+|import\s+\w+|=>|\{\s*\n)",
)


def detect_selection_context(text: str) -> tuple[str, str] | None:
    """Detect high-value contextual quick action for highlighted text cleanly in 0ms."""
    clean = (text or "").strip()
    if not clean:
        return None
    if _URL_CTX_RE.search(clean):
        return ("open_url", "Open Link")
    if _CODE_CTX_RE.search(clean):
        return ("fix_error", "Explain / Fix")
    if len(clean) <= 220 and _REMIND_CTX_RE.search(clean):
        return ("remind", "Add Reminder")
    return None


class SelectionDockPopup(QWidget):
    """Tiny single glowing Sparkle button near highlighted text or paused compose cursor."""

    action_chosen = Signal(str, str)  # (mode, selected_text)
    dismissed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._text = ""
        self._anchor_pos = QPoint(0, 0)
        self._expanded = False
        self._smart_mode = ""
        self._mode_kind = "selection"  # "selection" | "compose"
        self._shown_at = 0.0
        self._hovered = False
        self._screen_geo = QRect(0, 0, 40, 40)
        self._ls_ready = False

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | (Qt.WindowType.Window if is_wayland_session() else Qt.WindowType.Tool)
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setMouseTracking(True)

        self._auto_hide = QTimer(self)
        self._auto_hide.setSingleShot(True)
        self._auto_hide.timeout.connect(self.hide)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(3, 3, 3, 3)
        lay.setSpacing(3)

        self._spark_btn = QPushButton()
        self._spark_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._spark_btn.setMouseTracking(True)
        self._spark_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._spark_btn.setFixedSize(30, 30)
        self._spark_btn.setIcon(make_icon("sparkles", "#7dd3fc", 16))
        self._spark_btn.setIconSize(QSize(16, 16))
        self._spark_btn.setStyleSheet(
            "QPushButton { background: transparent; border: none; border-radius: 15px; padding: 0; }"
            "QPushButton:hover { background-color: rgba(56, 189, 248, 52); }"
        )
        self._spark_btn.clicked.connect(self._on_spark_clicked)
        lay.addWidget(self._spark_btn)

        self._actions_wrap = QWidget()
        self._actions_wrap.setVisible(False)
        wrap_lay = QHBoxLayout(self._actions_wrap)
        wrap_lay.setContentsMargins(0, 0, 0, 0)
        wrap_lay.setSpacing(0)

        self._sel_row = QWidget()
        act_lay = QHBoxLayout(self._sel_row)
        act_lay.setContentsMargins(2, 0, 4, 0)
        act_lay.setSpacing(2)

        self._smart_btn = QPushButton("")
        self._smart_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._smart_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._smart_btn.setFixedHeight(24)
        self._smart_btn.setVisible(False)
        self._smart_btn.setStyleSheet(
            "QPushButton { background-color: rgba(168, 85, 247, 72); color: #f5f3ff; "
            "border: 1px solid rgba(192, 132, 252, 130); border-radius: 8px; "
            "padding: 2px 9px; font-size: 11px; font-weight: 700; }"
            "QPushButton:hover { background-color: rgba(168, 85, 247, 115); color: #ffffff; }"
        )
        self._smart_btn.clicked.connect(lambda: self._trigger(self._smart_mode))
        act_lay.addWidget(self._smart_btn)

        for mode, label in (
            ("translate", "Translate"),
            ("summarize", "Summary"),
            ("proofread", "Proofread"),
            ("friendly", "Rewrite"),
            ("ask", "Ask"),
        ):
            btn = QPushButton(label)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFixedHeight(25)
            btn.setStyleSheet(
                "QPushButton { background: transparent; color: #f1f5f9; border: none; "
                "border-radius: 9px; padding: 2px 9px; font-size: 11px; font-weight: 600; }"
                "QPushButton:hover { background-color: rgba(56, 189, 248, 72); color: #ffffff; }"
            )
            btn.clicked.connect(lambda _c=False, m=mode: self._trigger(m))
            act_lay.addWidget(btn)
        wrap_lay.addWidget(self._sel_row)

        self._compose_row = QWidget()
        self._compose_row.setVisible(False)
        comp_lay = QHBoxLayout(self._compose_row)
        comp_lay.setContentsMargins(2, 0, 4, 0)
        comp_lay.setSpacing(2)
        for mode, label in (
            ("compose", "Compose"),
            ("compose_clipboard", "Polish Clipboard"),
            ("compose_ask", "Ask AI"),
        ):
            btn = QPushButton(label)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFixedHeight(24)
            is_primary = mode == "compose"
            btn.setStyleSheet(
                (
                    "QPushButton { background-color: rgba(168, 85, 247, 72); color: #f5f3ff; "
                    "border: 1px solid rgba(192, 132, 252, 130); border-radius: 8px; "
                    "padding: 2px 9px; font-size: 11px; font-weight: 700; }"
                    "QPushButton:hover { background-color: rgba(168, 85, 247, 115); color: #ffffff; }"
                )
                if is_primary
                else (
                    "QPushButton { background: transparent; color: #f1f5f9; border: none; "
                    "border-radius: 8px; padding: 2px 8px; font-size: 11px; font-weight: 600; }"
                    "QPushButton:hover { background-color: rgba(56, 189, 248, 68); color: #ffffff; }"
                )
            )
            btn.clicked.connect(lambda _c=False, m=mode: self._trigger(m))
            comp_lay.addWidget(btn)
        wrap_lay.addWidget(self._compose_row)

        lay.addWidget(self._actions_wrap)

        self.adjustSize()

    @property
    def is_expanded(self) -> bool:
        return self._expanded

    def is_within_grace(self, grace_sec: float = 0.55) -> bool:
        return (time.monotonic() - self._shown_at) < grace_sec

    def _restart_auto_hide(self, ms: int) -> None:
        if self._hovered:
            self._auto_hide.stop()
        else:
            self._auto_hide.start(ms)

    def _trigger(self, mode: str) -> None:
        txt = self._text
        kind = self._mode_kind
        self.hide()
        self._auto_hide.stop()
        if txt or kind == "compose":
            self.action_chosen.emit(mode, txt)

    def screen_geometry(self) -> QRect:
        if is_wayland_session() and not self._screen_geo.isEmpty():
            return QRect(self._screen_geo)
        return self.geometry()

    def _ensure_layer_shell(self, x: int, y: int) -> None:
        if not is_wayland_session():
            return
        if not self._ls_ready:
            self._ls_ready = configure_layer_window(
                self,
                layer=LAYER_OVERLAY,
                anchors=ANCHOR_TOP | ANCHOR_LEFT,
                margins=(x, y, 0, 0),
                keyboard=KB_NONE,
                exclusive_zone=-1,
                scope="navox-pill",
            )
        else:
            move_layer_window(self, x, y, 0, 0)

    def _reposition(self) -> None:
        self._actions_wrap.updateGeometry()
        if self.layout():
            self.layout().invalidate()
            self.layout().activate()
        self.adjustSize()
        self.setFixedSize(self.sizeHint())

        pos = self._anchor_pos
        screen = QApplication.screenAt(pos) or QApplication.primaryScreen()
        is_compact = (not self._expanded) and self.width() <= 45
        if is_compact and self._mode_kind == "compose":
            # Center the circular pen badge directly over the '|' text caret line
            x = pos.x() - (self.width() // 2)
            y = pos.y() - (self.height() // 2)
        else:
            x = pos.x() - (17 if is_compact else self.width() // 2)
            y = pos.y() - self.height() - 12
        if screen:
            geo = screen.availableGeometry()
            x = max(geo.left() + 8, min(x, geo.right() - self.width() - 8))
            if is_compact and self._mode_kind == "compose":
                y = max(geo.top() + 4, min(y, geo.bottom() - self.height() - 4))
            elif y < geo.top() + 8:
                y = min(geo.bottom() - self.height() - 8, pos.y() + 18)
        self._screen_geo = QRect(x, y, self.width(), self.height())
        if is_wayland_session():
            self._ensure_layer_shell(x, y)
            if self.isVisible():
                set_layer_blur(self, True, rect=(1, 1, max(8, self.width() - 2), max(8, self.height() - 2)), radius=max(8, self.height() // 2))
        else:
            self.move(x, y)

    def expand(self) -> None:
        if not self._text and self._mode_kind != "compose":
            return
        self._expanded = True
        self._sel_row.setVisible(self._mode_kind == "selection")
        self._compose_row.setVisible(self._mode_kind == "compose")
        self._actions_wrap.setVisible(True)
        self._reposition()
        self._restart_auto_hide(20000)

    def _on_spark_clicked(self) -> None:
        if self._mode_kind == "compose":
            self._trigger("compose")
            return
        self.toggle_expanded()

    def toggle_expanded(self) -> None:
        if self._expanded:
            self._expanded = False
            self._actions_wrap.setVisible(False)
            self._reposition()
            self._restart_auto_hide(12000)
        else:
            self.expand()

    def show_for_selection(self, text: str, cursor_pos: QPoint | None = None) -> None:
        clean = (text or "").strip()
        if not clean:
            return
        self._mode_kind = "selection"
        self._text = clean
        self._anchor_pos = cursor_pos or QCursor.pos()
        self._shown_at = time.monotonic()
        self._sel_row.setVisible(True)
        self._compose_row.setVisible(False)
        self._spark_btn.setText("")
        self._spark_btn.setFixedSize(30, 30)
        self._spark_btn.setStyleSheet(
            "QPushButton { background: transparent; border: none; border-radius: 15px; padding: 0; }"
            "QPushButton:hover { background-color: rgba(56, 189, 248, 52); }"
        )
        ctx = detect_selection_context(clean)
        if ctx is not None:
            self._smart_mode, smart_label = ctx
            self._smart_btn.setText(smart_label)
            self._smart_btn.setVisible(True)
            self._spark_btn.setIcon(make_icon("sparkles", "#e879f9", 16))
        else:
            self._smart_mode = ""
            self._smart_btn.setVisible(False)
            self._spark_btn.setIcon(make_icon("sparkles", "#7dd3fc", 16))
        self._expanded = False
        self._actions_wrap.setVisible(False)
        self._reposition()
        self.show()
        if is_wayland_session():
            move_layer_window(self, self._screen_geo.x(), self._screen_geo.y(), 0, 0)
            set_layer_blur(self, True, rect=(1, 1, max(8, self.width() - 2), max(8, self.height() - 2)), radius=max(8, self.height() // 2))
        self.raise_()
        self._restart_auto_hide(16000)

    def show_for_compose(self, cursor_pos: QPoint | None = None) -> None:
        """Apple-style tiny circular Pen button right above/beside the blinking caret."""
        self._mode_kind = "compose"
        self._text = ""
        self._smart_mode = ""
        self._smart_btn.setVisible(False)
        self._anchor_pos = cursor_pos or QCursor.pos()
        self._shown_at = time.monotonic()
        self._sel_row.setVisible(False)
        self._compose_row.setVisible(True)
        self._spark_btn.setText("")
        self._spark_btn.setFixedSize(26, 26)
        self._spark_btn.setStyleSheet(
            "QPushButton { background: rgba(168, 85, 247, 56); "
            "border: none; border-radius: 13px; padding: 0; }"
            "QPushButton:hover { background: rgba(168, 85, 247, 135); }"
        )
        self._spark_btn.setIcon(make_icon("pen", "#e9d5ff", 14))
        self._spark_btn.setToolTip("Compose (Alt+W)")
        self._expanded = False
        self._actions_wrap.setVisible(False)
        self._reposition()
        self.show()
        if is_wayland_session():
            move_layer_window(self, self._screen_geo.x(), self._screen_geo.y(), 0, 0)
            set_layer_blur(self, True, rect=(1, 1, max(8, self.width() - 2), max(8, self.height() - 2)), radius=max(8, self.height() // 2))
        self.raise_()
        self._restart_auto_hide(15000)

    def enterEvent(self, event) -> None:
        self._hovered = True
        self._auto_hide.stop()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        if self.isVisible():
            timeout_ms = 15000 if self._mode_kind == "compose" and not self._expanded else (9000 if self._expanded else 8000)
            self._auto_hide.start(timeout_ms)
        super().leaveEvent(event)

    def hideEvent(self, event) -> None:
        self._hovered = False
        self._auto_hide.stop()
        self._expanded = False
        self._actions_wrap.setVisible(False)
        set_layer_blur(self, False)
        super().hideEvent(event)
        self.dismissed.emit()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(1.0, 1.0, self.width() - 2.0, self.height() - 2.0)
        r = rect.height() / 2.0
        _paint_inline_glass(p, rect, r, purple_accent=(self._mode_kind == "compose"))
        p.end()


class ComposePopover(QWidget):
    """Apple Intelligence-style inline glass popover for both Compose and Selection Writing Tools."""

    insert_requested = Signal(str, str, str)  # (text, win_id, win_cls)
    ask_hud_requested = Signal(str, str)  # (source_text, result_text)
    cancelled = Signal(str)  # (win_id)
    activity_signal = Signal()
    _generation_done = Signal(int, dict)  # (seq, res)

    _GLOW_PAD = 8
    _MODE_META: dict[str, tuple[str, str, str]] = {
        "compose": ("Compose", "pen", "Writing..."),
        "translate": ("Translate", "sparkles", "Translating..."),
        "summarize": ("Summary", "sparkles", "Summarizing..."),
        "proofread": ("Proofread", "sparkles", "Proofreading..."),
        "friendly": ("Rewrite", "sparkles", "Rewriting..."),
        "professional": ("Formal", "sparkles", "Refining..."),
        "concise": ("Shorter", "sparkles", "Condensing..."),
        "fix_error": ("Explain / Fix", "sparkles", "Analyzing..."),
    }

    def __init__(
        self,
        apple_suite: Any,
        parent: QWidget | None = None,
        global_cursor_fn: Callable[[], QPoint] | None = None,
    ) -> None:
        super().__init__(parent)
        self.apple = apple_suite
        self._global_cursor_fn = global_cursor_fn
        self._target_win_id = ""
        self._target_win_cls = ""
        self._popover_mode = "compose"  # "compose" | "selection"
        self._active_action = "compose"
        self._tone = "auto"
        self._target_lang = "auto"
        self._source_text = ""
        self._last_prompt = ""
        self._last_result = ""
        self._busy = False
        self._req_seq = 0
        self._tone_buttons: dict[str, QPushButton] = {}
        self._sel_mode_buttons: dict[str, QPushButton] = {}
        self._lang_buttons: dict[str, QPushButton] = {}
        self._screen_geo = QRect(0, 0, 444, 140)
        self._ls_ready = False
        self._drag_start_ptr: QPoint | None = None
        self._drag_start_win: QPoint = QPoint(0, 0)

        self.setWindowTitle("Navox Writing Tools")
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedWidth(444)

        root = QVBoxLayout(self)
        root.setContentsMargins(self._GLOW_PAD + 14, self._GLOW_PAD + 11, self._GLOW_PAD + 14, self._GLOW_PAD + 12)
        root.setSpacing(8)

        hdr = QHBoxLayout()
        hdr.setSpacing(6)
        self._icon_lbl = QLabel()
        self._icon_lbl.setCursor(Qt.CursorShape.OpenHandCursor)
        self._icon_lbl.setToolTip("Drag header to move")
        self._icon_lbl.setPixmap(make_icon("pen", "#c084fc", 15).pixmap(15, 15))
        hdr.addWidget(self._icon_lbl)
        self._title_lbl = QLabel("Compose")
        self._title_lbl.setCursor(Qt.CursorShape.OpenHandCursor)
        self._title_lbl.setToolTip("Drag header to move")
        self._title_lbl.setStyleSheet("font-size: 12px; font-weight: 700; color: #f8fafc; letter-spacing: 0.2px;")
        hdr.addWidget(self._title_lbl)
        hdr.addStretch(1)

        self._tone_wrap = QWidget()
        tone_lay = QHBoxLayout(self._tone_wrap)
        tone_lay.setContentsMargins(0, 0, 0, 0)
        tone_lay.setSpacing(3)
        for t_key, t_label in (
            ("auto", "Auto"),
            ("friendly", "Friendly"),
            ("professional", "Pro"),
            ("concise", "Concise"),
        ):
            t_btn = QPushButton(t_label)
            t_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            t_btn.setFixedHeight(22)
            t_btn.clicked.connect(lambda _c=False, tk=t_key: self._set_tone(tk))
            self._tone_buttons[t_key] = t_btn
            tone_lay.addWidget(t_btn)
        hdr.addWidget(self._tone_wrap)

        self._sel_modes_wrap = QWidget()
        self._sel_modes_wrap.setVisible(False)
        sm_lay = QHBoxLayout(self._sel_modes_wrap)
        sm_lay.setContentsMargins(0, 0, 0, 0)
        sm_lay.setSpacing(3)
        for m_key, m_label in (
            ("translate", "Translate"),
            ("summarize", "Summary"),
            ("proofread", "Proofread"),
            ("friendly", "Rewrite"),
        ):
            m_btn = QPushButton(m_label)
            m_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            m_btn.setFixedHeight(22)
            m_btn.clicked.connect(lambda _c=False, mk=m_key: self._switch_selection_mode(mk))
            self._sel_mode_buttons[m_key] = m_btn
            sm_lay.addWidget(m_btn)
        hdr.addWidget(self._sel_modes_wrap)

        close_btn = QPushButton()
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setFixedSize(22, 22)
        close_btn.setIcon(make_icon("close", "#94a3b8", 12))
        close_btn.setStyleSheet(
            "QPushButton { background: transparent; border: none; border-radius: 11px; }"
            "QPushButton:hover { background: rgba(255,255,255,24); }"
        )
        close_btn.clicked.connect(self.cancel_close)
        hdr.addWidget(close_btn)
        root.addLayout(hdr)

        self._inp_wrap = QWidget()
        inp_row = QHBoxLayout(self._inp_wrap)
        inp_row.setContentsMargins(0, 0, 0, 0)
        inp_row.setSpacing(6)
        self.prompt_edit = QLineEdit()
        self.prompt_edit.setPlaceholderText("Describe what to write in any language... (Enter)")
        self.prompt_edit.setStyleSheet(
            "QLineEdit { background: rgba(15, 23, 42, 165); color: #f8fafc; "
            "border: 1px solid rgba(148, 163, 184, 80); border-radius: 10px; "
            "padding: 7px 10px; font-size: 12.5px; }"
            "QLineEdit:focus { border: 1px solid rgba(192, 132, 252, 210); }"
        )
        self.prompt_edit.returnPressed.connect(self.generate_from_prompt)
        self.prompt_edit.textChanged.connect(lambda _t: self.activity_signal.emit())
        inp_row.addWidget(self.prompt_edit, 1)

        self.gen_btn = QPushButton("Write")
        self.gen_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.gen_btn.setFixedHeight(31)
        self.gen_btn.setStyleSheet(
            "QPushButton { background: rgba(168, 85, 247, 140); color: #ffffff; "
            "border: 1px solid rgba(216, 180, 254, 180); border-radius: 10px; "
            "padding: 0 14px; font-size: 12px; font-weight: 700; }"
            "QPushButton:hover { background: rgba(168, 85, 247, 185); }"
            "QPushButton:disabled { opacity: 0.5; }"
        )
        self.gen_btn.clicked.connect(self.generate_from_prompt)
        inp_row.addWidget(self.gen_btn)
        root.addWidget(self._inp_wrap)

        self._lang_wrap = QWidget()
        self._lang_wrap.setVisible(False)
        lang_lay = QHBoxLayout(self._lang_wrap)
        lang_lay.setContentsMargins(0, 0, 0, 0)
        lang_lay.setSpacing(4)
        lang_lbl = QLabel("To:")
        lang_lbl.setStyleSheet("font-size: 11px; font-weight: 600; color: #94a3b8;")
        lang_lay.addWidget(lang_lbl)
        for l_key, l_label in (
            ("auto", "Auto"),
            ("Uzbek", "O'zbek"),
            ("English", "English"),
            ("Russian", "Русский"),
            ("Turkish", "Türk"),
        ):
            l_btn = QPushButton(l_label)
            l_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            l_btn.setFixedHeight(22)
            l_btn.clicked.connect(lambda _c=False, lk=l_key: self._set_target_lang(lk))
            self._lang_buttons[l_key] = l_btn
            lang_lay.addWidget(l_btn)
        lang_lay.addStretch(1)
        root.addWidget(self._lang_wrap)

        self.status_lbl = QLabel("")
        self.status_lbl.setVisible(False)
        self.status_lbl.setWordWrap(True)
        self.status_lbl.setStyleSheet("font-size: 11.5px; font-weight: 600; color: #bae6fd; padding: 2px 2px;")
        root.addWidget(self.status_lbl)

        self.preview_box = QTextEdit()
        self.preview_box.setReadOnly(True)
        self.preview_box.setVisible(False)
        self.preview_box.setMinimumHeight(74)
        self.preview_box.setMaximumHeight(190)
        self.preview_box.setStyleSheet(
            "QTextEdit { background: rgba(10, 15, 28, 150); color: #f8fafc; "
            "border: 1px solid rgba(148, 163, 184, 52); border-radius: 11px; "
            "padding: 8px 10px; font-size: 12.5px; line-height: 1.45; }"
        )
        root.addWidget(self.preview_box)

        self.result_bar = QWidget()
        self.result_bar.setVisible(False)
        res_lay = QHBoxLayout(self.result_bar)
        res_lay.setContentsMargins(0, 0, 0, 0)
        res_lay.setSpacing(5)

        self.insert_btn = QPushButton("Insert")
        self.insert_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.insert_btn.setFixedHeight(27)
        self.insert_btn.setStyleSheet(
            "QPushButton { background: rgba(56, 189, 248, 138); color: #ffffff; "
            "border: 1px solid rgba(125, 211, 252, 190); border-radius: 9px; "
            "padding: 0 13px; font-size: 11.5px; font-weight: 700; }"
            "QPushButton:hover { background: rgba(56, 189, 248, 180); }"
        )
        self.insert_btn.clicked.connect(self._on_insert)
        res_lay.addWidget(self.insert_btn)

        self.copy_btn = QPushButton("Copy")
        self.copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_btn.setFixedHeight(27)
        self.copy_btn.setStyleSheet(
            "QPushButton { background: rgba(255,255,255,18); color: #e2e8f0; "
            "border: 1px solid rgba(255,255,255,36); border-radius: 9px; "
            "padding: 0 10px; font-size: 11px; font-weight: 600; }"
            "QPushButton:hover { background: rgba(255,255,255,34); }"
        )
        self.copy_btn.clicked.connect(self._on_copy)
        res_lay.addWidget(self.copy_btn)
        res_lay.addStretch(1)

        for action_mode, label in (("concise", "Shorter"), ("professional", "Formal"), ("retry", "Retry")):
            r_btn = QPushButton(label)
            r_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            r_btn.setFixedHeight(26)
            r_btn.setStyleSheet(
                "QPushButton { background: transparent; color: #bae6fd; border: 1px solid rgba(125,211,252,65); "
                "border-radius: 8px; padding: 0 8px; font-size: 11px; font-weight: 600; }"
                "QPushButton:hover { background: rgba(56,189,248,45); }"
            )
            r_btn.clicked.connect(lambda _c=False, m=action_mode: self._refine(m))
            res_lay.addWidget(r_btn)

        self._ask_btn = QPushButton("Ask")
        self._ask_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._ask_btn.setFixedHeight(26)
        self._ask_btn.setVisible(False)
        self._ask_btn.setToolTip("Continue in Navox Chat")
        self._ask_btn.setStyleSheet(
            "QPushButton { background: rgba(168,85,247,55); color: #f3e8ff; "
            "border: 1px solid rgba(192,132,252,115); border-radius: 8px; "
            "padding: 0 8px; font-size: 11px; font-weight: 600; }"
            "QPushButton:hover { background: rgba(168,85,247,100); color: #ffffff; }"
        )
        self._ask_btn.clicked.connect(self._on_ask_in_hud)
        res_lay.addWidget(self._ask_btn)
        root.addWidget(self.result_bar)

        self._generation_done.connect(self._on_generation_done)
        self._set_tone("auto")
        self.adjustSize()

    def _style_header_pills(self, buttons: dict[str, QPushButton], active_key: str, accent_purple: bool) -> None:
        rgb = "168,85,247" if accent_purple else "56,189,248"
        bd_rgb = "216,180,254" if accent_purple else "125,211,252"
        for key, btn in buttons.items():
            active = key == active_key
            btn.setStyleSheet(
                f"QPushButton {{ background: rgba({rgb},95); color: #ffffff; "
                f"border: 1px solid rgba({bd_rgb},155); border-radius: 8px; "
                f"padding: 0 8px; font-size: 10.5px; font-weight: 700; }}"
                if active
                else "QPushButton { background: rgba(255,255,255,10); color: #cbd5e1; "
                "border: none; border-radius: 8px; padding: 0 8px; font-size: 10.5px; font-weight: 600; }"
                "QPushButton:hover { background: rgba(255,255,255,22); color: #ffffff; }"
            )

    def _set_tone(self, tone: str) -> None:
        self._tone = tone
        self._style_header_pills(self._tone_buttons, tone, accent_purple=True)

    def _set_target_lang(self, lang: str, rerun: bool = True) -> None:
        self._target_lang = lang or "auto"
        self._style_header_pills(self._lang_buttons, self._target_lang, accent_purple=False)
        if rerun and self._popover_mode == "selection" and self._active_action == "translate" and self._source_text:
            self._run_writing_async(self._source_text, mode="translate", target_language=self._target_lang)

    def _sync_popover_blur(self, enabled: bool) -> None:
        if not is_wayland_session():
            return
        if not enabled:
            set_layer_blur(self, False)
            return
        pad = self._GLOW_PAD
        set_layer_blur(self, True, rect=(pad, pad, max(20, self.width() - pad * 2), max(20, self.height() - pad * 2)), radius=18)

    def _move_clamped(self, x: int, y: int) -> None:
        self.adjustSize()
        pos_pt = QPoint(x, y)
        screen = QApplication.screenAt(pos_pt) or QApplication.primaryScreen()
        nx, ny = int(x), int(y)
        if screen:
            geo = screen.availableGeometry()
            nx = max(geo.left() + 12, min(nx, geo.right() - self.width() - 12))
            ny = max(geo.top() + 12, min(ny, geo.bottom() - self.height() - 12))
        self._screen_geo = QRect(nx, ny, self.width(), self.height())
        kb_mode = KB_NONE if self._popover_mode == "selection" else KB_ON_DEMAND
        if is_wayland_session():
            if not self._ls_ready:
                self._ls_ready = configure_layer_window(
                    self,
                    layer=LAYER_OVERLAY,
                    anchors=ANCHOR_TOP | ANCHOR_LEFT,
                    margins=(nx, ny, 0, 0),
                    keyboard=kb_mode,
                    exclusive_zone=-1,
                    scope="navox-compose",
                )
            else:
                set_layer_keyboard(self, kb_mode)
                move_layer_window(self, nx, ny, 0, 0)
            if self.isVisible():
                self._sync_popover_blur(True)
        else:
            self.move(nx, ny)

    def _reclamp_in_place(self) -> None:
        self.adjustSize()
        cur_pt = self._screen_geo.topLeft() if (is_wayland_session() and not self._screen_geo.isEmpty()) else self.pos()
        self._move_clamped(cur_pt.x(), cur_pt.y())

    def _resize_and_place(self, anchor_pos: QPoint | None = None) -> None:
        self.adjustSize()
        pos = anchor_pos or QCursor.pos()
        screen = QApplication.screenAt(pos) or QApplication.primaryScreen()
        x = pos.x() - (self.width() // 2)
        y = pos.y() - self.height() - 16
        if screen:
            geo = screen.availableGeometry()
            if y < geo.top() + 12:
                y = pos.y() + 20
        self._move_clamped(x, y)

    def _apply_header_meta(self, action: str) -> None:
        title, icon_name, _busy_msg = self._MODE_META.get(action, ("Writing Tools", "sparkles", "Working..."))
        icon_col = "#c084fc" if icon_name == "pen" else "#7dd3fc"
        self._icon_lbl.setPixmap(make_icon(icon_name, icon_col, 15).pixmap(15, 15))
        self._title_lbl.setText(title)

    def open_at(self, anchor_pos: QPoint | None = None, win_id: str = "", win_cls: str = "") -> None:
        self._popover_mode = "compose"
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, False)
        self._active_action = "compose"
        self._source_text = ""
        self._target_win_id = win_id
        self._target_win_cls = win_cls
        self._last_result = ""
        self._apply_header_meta("compose")
        self._tone_wrap.setVisible(True)
        self._sel_modes_wrap.setVisible(False)
        self._lang_wrap.setVisible(False)
        self._inp_wrap.setVisible(True)
        self.insert_btn.setText("Insert")
        self._ask_btn.setVisible(False)
        self.copy_btn.setText("Copy")
        self.status_lbl.setVisible(False)
        self.preview_box.clear()
        self.preview_box.setVisible(False)
        self.result_bar.setVisible(False)
        self.prompt_edit.clear()
        self._resize_and_place(anchor_pos)
        self.show()
        if is_wayland_session():
            move_layer_window(self, self._screen_geo.x(), self._screen_geo.y(), 0, 0)
            self._sync_popover_blur(True)
        self.raise_()
        self.activateWindow()
        self.prompt_edit.setFocus()

    def open_for_selection(
        self,
        text: str,
        mode: str = "translate",
        anchor_pos: QPoint | None = None,
        win_id: str = "",
        win_cls: str = "",
    ) -> None:
        """Open inline frosted glass result popover directly beside highlighted text."""
        clean_mode = (mode or "translate").strip().lower()
        self._popover_mode = "selection"
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self._active_action = clean_mode
        self._source_text = (text or "").strip()
        self._last_prompt = self._source_text
        self._target_win_id = win_id
        self._target_win_cls = win_cls
        self._last_result = ""
        self._apply_header_meta(clean_mode)
        self._style_header_pills(self._sel_mode_buttons, clean_mode, accent_purple=False)
        self._tone_wrap.setVisible(False)
        self._sel_modes_wrap.setVisible(True)
        self._lang_wrap.setVisible(clean_mode == "translate")
        self._set_target_lang(self._target_lang, rerun=False)
        self._inp_wrap.setVisible(False)
        self.insert_btn.setText("Replace")
        self._ask_btn.setVisible(True)
        self.copy_btn.setText("Copy")
        self.preview_box.clear()
        self.preview_box.setVisible(False)
        self.result_bar.setVisible(False)
        self._resize_and_place(anchor_pos)
        self.show()
        if is_wayland_session():
            move_layer_window(self, self._screen_geo.x(), self._screen_geo.y(), 0, 0)
            self._sync_popover_blur(True)
        self.raise_()
        if self._source_text:
            self._run_writing_async(self._source_text, mode=clean_mode, target_language=self._target_lang)

    def _switch_selection_mode(self, mode: str) -> None:
        if not self._source_text:
            return
        self._active_action = mode
        self._apply_header_meta(mode)
        self._style_header_pills(self._sel_mode_buttons, mode, accent_purple=False)
        self._lang_wrap.setVisible(mode == "translate")
        self._run_writing_async(self._source_text, mode=mode, target_language=self._target_lang)

    def _run_writing_async(self, text: str, mode: str, tone: str = "", target_language: str = "") -> None:
        self.activity_signal.emit()
        self._req_seq += 1
        seq = self._req_seq
        self._busy = True
        self.gen_btn.setEnabled(False)
        busy_msg = self._MODE_META.get(mode, ("", "", "Working..."))[2]
        if mode == "translate":
            if target_language and target_language.lower() != "auto":
                busy_msg = f"Translating to {target_language}..."
            else:
                busy_msg = "Translating..."
        self.status_lbl.setText(busy_msg)
        self.status_lbl.setVisible(True)
        self._reclamp_in_place()

        def _worker() -> None:
            try:
                res = self.apple.writing_tool(
                    text=text,
                    mode=mode,
                    target_language=target_language if mode == "translate" else "",
                    tone=tone,
                )
            except Exception as exc:
                res = {"ok": False, "error": str(exc)}
            self._generation_done.emit(seq, res)

        threading.Thread(target=_worker, daemon=True).start()

    @Slot()
    def generate_from_prompt(self) -> None:
        prompt = self.prompt_edit.text().strip()
        if not prompt:
            return
        self._last_prompt = prompt
        self._run_writing_async(prompt, mode="compose", tone=self._tone)

    def _refine(self, action_mode: str) -> None:
        if action_mode == "retry":
            if self._popover_mode == "selection" and self._source_text:
                self._run_writing_async(self._source_text, mode=self._active_action, target_language=self._target_lang)
            elif self._last_prompt:
                self._run_writing_async(self._last_prompt, mode="compose", tone=self._tone)
            return
        if self._last_result:
            self._run_writing_async(self._last_result, mode=action_mode)

    def _on_ask_in_hud(self) -> None:
        src = self._source_text or self._last_result
        res = self._last_result
        self.hide()
        if src:
            self.ask_hud_requested.emit(src, res)

    @Slot(int, dict)
    def _on_generation_done(self, seq: int, res: dict) -> None:
        if seq != self._req_seq:
            return
        self._busy = False
        self.gen_btn.setEnabled(True)
        if not res.get("ok"):
            self.status_lbl.setText(str(res.get("error") or "Writing Tools failed."))
            self.status_lbl.setVisible(True)
            self._reclamp_in_place()
            return
        txt = str(res.get("result") or "").strip()
        self._last_result = txt
        self.copy_btn.setText("Copy")
        self.status_lbl.setVisible(False)
        self.preview_box.setPlainText(txt)
        self.preview_box.setVisible(True)
        self.result_bar.setVisible(True)
        self._reclamp_in_place()

    def _on_copy(self) -> None:
        if not self._last_result:
            return
        cb = QGuiApplication.clipboard()
        if cb is not None:
            cb.setText(self._last_result)
        self.copy_btn.setText("Copied")

    def _on_insert(self) -> None:
        txt = self._last_result
        wid, wcls = self._target_win_id, self._target_win_cls
        self.hide()
        if txt:
            self.insert_requested.emit(txt, wid, wcls)

    @Slot()
    def cancel_close(self) -> None:
        wid = self._target_win_id
        self.hide()
        self.cancelled.emit(wid)

    def hideEvent(self, event) -> None:
        self._sync_popover_blur(False)
        super().hideEvent(event)

    def _current_pointer_global(self, event) -> QPoint:
        if self._global_cursor_fn is not None:
            pt = self._global_cursor_fn()
            if pt is not None and (pt.x() != 0 or pt.y() != 0):
                return QPoint(pt)
        return event.globalPosition().toPoint()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_start_win = QPoint(
                self._screen_geo.topLeft()
                if (is_wayland_session() and not self._screen_geo.isEmpty())
                else self.pos()
            )
            self._drag_start_ptr = self._current_pointer_global(event)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._drag_start_ptr is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            delta = self._current_pointer_global(event) - self._drag_start_ptr
            if delta.x() != 0 or delta.y() != 0:
                self._move_clamped(self._drag_start_win.x() + delta.x(), self._drag_start_win.y() + delta.y())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._drag_start_ptr is not None and event.button() == Qt.MouseButton.LeftButton:
            self._drag_start_ptr = None
            self.unsetCursor()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.cancel_close()
            return
        super().keyPressEvent(event)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pad = float(self._GLOW_PAD)
        rect = QRectF(pad, pad, self.width() - pad * 2.0, self.height() - pad * 2.0)
        _paint_inline_glass(p, rect, 18.0, purple_accent=(self._popover_mode == "compose"))
        p.end()
