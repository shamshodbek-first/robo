"""Passive D-Bus desktop notification capture, SQLite persistence, and AI Priority Digest."""

from __future__ import annotations

from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import threading
import time
from typing import Any, Callable

from navox.core.apple_suite import AppleIntelligenceSuite

_NOTIFY_HDR_RE = re.compile(r"interface=org\.freedesktop\.Notifications;\s*member=Notify\b")
_STR_LINE_RE = re.compile(r'^\s*string\s+"(.*)"\s*$')
_URGENCY_RE = re.compile(r"byte\s+(\d+)")
_IGNORED_APPS = {"navox", "navox ai", "navox timer", "navox reminder"}
_HIGH_URGENCY_RE = re.compile(
    r"(\botp\b|verification\s*code|login\s*code|auth(?:entication)?\s*code|tasdiqlash|kod|urgent|cancel(?:led)?|bekor|meeting|call|missed|battery\s*low|security|alert|deadline)",
    re.I,
)
_LOW_NOISE_RE = re.compile(r"(discount|promo|sale|newsletter|subscribe|liked your|replied in group|chegirma|aksiya)", re.I)


def classify_urgency(app_name: str, summary: str, body: str = "", dbus_urgency: int = 1) -> str:
    """Fast 0ms Apple 'Reduce Interruptions' priority classifier: 'high', 'normal', or 'low'."""
    if int(dbus_urgency) >= 2:
        return "high"
    haystack = f"{app_name} {summary} {body}"
    if _HIGH_URGENCY_RE.search(haystack):
        return "high"
    if int(dbus_urgency) == 0 or _LOW_NOISE_RE.search(haystack):
        return "low"
    return "normal"


def parse_dbus_notify_block(block: str) -> dict[str, Any] | None:
    """Parse one `dbus-monitor --session` Notify method_call block into structured metadata."""
    if not _NOTIFY_HDR_RE.search(block):
        return None
    strings: list[str] = []
    urgency = 1
    in_urgency = False
    for line in block.splitlines():
        m_str = _STR_LINE_RE.match(line)
        if m_str:
            val = m_str.group(1)
            strings.append(val)
            in_urgency = val == "urgency"
            continue
        if in_urgency:
            m_u = _URGENCY_RE.search(line)
            if m_u:
                urgency = int(m_u.group(1))
                in_urgency = False
    if not strings:
        return None

    app_name = strings[0].strip() if len(strings) >= 1 else "App"
    summary = strings[2].strip() if len(strings) >= 3 else ""
    body = strings[3].strip() if len(strings) >= 4 else ""
    if not summary and not body:
        return None
    return {
        "app_name": app_name or "System",
        "summary": summary[:280],
        "body": body[:600],
        "urgency": urgency,
        "created_at": time.time(),
    }


class NotificationMonitor:
    """Passively logs desktop notifications via dbus-monitor and produces Priority Digests."""

    def __init__(
        self,
        db_path: Path,
        apple_suite: AppleIntelligenceSuite | None = None,
        reduce_interruptions: bool = False,
        on_priority_alert: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.apple = apple_suite
        self.reduce_interruptions = bool(reduce_interruptions)
        self.on_priority_alert = on_priority_alert
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()
        self._proc: subprocess.Popen[str] | None = None
        self._thread: threading.Thread | None = None
        self._running = False

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS notifications (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    app_name TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    body TEXT NOT NULL,
                    urgency INTEGER DEFAULT 1,
                    created_at REAL NOT NULL
                );
                """
            )
            self._conn.commit()

    def record_notification(self, app_name: str, summary: str, body: str = "", urgency: int = 1, created_at: float | None = None) -> int:
        app_clean = (app_name or "System").strip()
        if app_clean.lower() in _IGNORED_APPS:
            return -1
        sum_clean = (summary or "").strip()
        body_clean = (body or "").strip()
        if not sum_clean and not body_clean:
            return -1
        ts = created_at if created_at is not None else time.time()
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO notifications(app_name, summary, body, urgency, created_at) VALUES (?, ?, ?, ?, ?)",
                (app_clean, sum_clean[:280], body_clean[:600], int(urgency), float(ts)),
            )
            self._conn.execute(
                "DELETE FROM notifications WHERE id NOT IN (SELECT id FROM notifications ORDER BY id DESC LIMIT 200)"
            )
            self._conn.commit()
            row_id = int(cur.lastrowid or 0)
        priority = classify_urgency(app_clean, sum_clean, body_clean, urgency)
        if self.reduce_interruptions and priority == "high" and self.on_priority_alert is not None:
            try:
                self.on_priority_alert(
                    {
                        "id": row_id,
                        "app_name": app_clean,
                        "summary": sum_clean[:280],
                        "body": body_clean[:600],
                        "urgency": urgency,
                        "priority": priority,
                        "created_at": ts,
                    }
                )
            except Exception:
                pass
        return row_id

    def set_reduce_interruptions(self, enabled: bool) -> None:
        self.reduce_interruptions = bool(enabled)

    def recent_notifications(self, limit: int = 25, max_age_hours: float = 24.0) -> list[dict[str, Any]]:
        cutoff = time.time() - max(1.0, max_age_hours) * 3600.0
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, app_name, summary, body, urgency, created_at FROM notifications WHERE created_at >= ? ORDER BY id DESC LIMIT ?",
                (cutoff, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def start(self) -> None:
        if self._running or not shutil.which("dbus-monitor"):
            return
        self._running = True
        self._thread = threading.Thread(target=self._listen_loop, daemon=True, name="navox-notif-mon")
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        if self._proc is not None:
            try:
                self._proc.terminate()
            except Exception:
                pass
            self._proc = None
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass

    def __del__(self) -> None:
        try:
            self.stop()
        except Exception:
            pass

    def _listen_loop(self) -> None:
        cmd = [
            "dbus-monitor",
            "--session",
            "type='method_call',interface='org.freedesktop.Notifications',member='Notify'",
        ]
        while self._running:
            try:
                self._proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                )
                buf: list[str] = []
                assert self._proc.stdout is not None
                for line in self._proc.stdout:
                    if not self._running:
                        break
                    if line.startswith("method call ") or line.startswith("signal "):
                        if buf:
                            parsed = parse_dbus_notify_block("\n".join(buf))
                            if parsed:
                                self.record_notification(**parsed)
                            buf.clear()
                    buf.append(line.rstrip("\n"))
                if buf:
                    parsed = parse_dbus_notify_block("\n".join(buf))
                    if parsed:
                        self.record_notification(**parsed)
            except Exception:
                pass
            if self._running:
                time.sleep(2.0)

    def summarize_priority(self, limit: int = 25) -> dict[str, Any]:
        """Group and summarize recent notifications, elevating urgent messages first."""
        items = self.recent_notifications(limit=limit)
        if not items:
            return {
                "ok": True,
                "count": 0,
                "title": "All Caught Up",
                "summary": "No recent notifications recorded in the last 24 hours.",
                "highlights": ["Passive monitor is active in background"],
            }

        lines = []
        for it in items:
            urg = "HIGH" if int(it.get("urgency", 1)) >= 2 else "normal"
            ts = time.strftime("%H:%M", time.localtime(float(it["created_at"])))
            body = (it.get("body") or "").replace("\n", " ")[:120]
            lines.append(f"[{ts} | {urg} | {it['app_name']}] {it['summary']}: {body}")
        raw_feed = "\n".join(lines)

        if self.apple is not None and self.apple.api_key:
            prompt = (
                "You are Apple Intelligence Priority Notifications. Given recent desktop notifications below, "
                "prioritize urgent/human messages (meetings, OTP codes, direct chats, battery/security alerts) above noise "
                "and group repetitive app alerts.\n"
                "Return valid JSON only:\n"
                '{"title": "e.g. 3 Priority Alerts • 14 Total", "summary": "1-2 crisp sentences", '
                '"highlights": ["up to 4 bullet strings ordered highest priority first"]}\n\n'
                f"NOTIFICATIONS:\n{raw_feed[:6500]}"
            )
            ok, payload = self.apple._generate([{"text": prompt}])
            if ok:
                import json

                txt = "\n".join(p.get("text", "") for p in payload["parts"] if p.get("text") and not p.get("thought")).strip()
                m = re.search(r"\{.*\}", txt, re.S)
                if m:
                    try:
                        parsed = json.loads(m.group(0))
                        return {
                            "ok": True,
                            "count": len(items),
                            "title": str(parsed.get("title") or f"{len(items)} Recent Notifications"),
                            "summary": str(parsed.get("summary") or "").strip(),
                            "highlights": [str(x).strip() for x in (parsed.get("highlights") or []) if str(x).strip()][:4],
                        }
                    except Exception:
                        pass

        # Fast offline fallback if offline or API unavailable
        sorted_items = sorted(items, key=lambda x: (-int(x.get("urgency", 1)), -float(x.get("created_at", 0))))
        highlights = [
            f"{it['app_name']}: {it['summary']}" + (f" — {it['body'][:55]}" if it.get("body") else "")
            for it in sorted_items[:4]
        ]
        urgent_n = sum(1 for it in items if int(it.get("urgency", 1)) >= 2)
        return {
            "ok": True,
            "count": len(items),
            "title": f"{urgent_n} Priority • {len(items)} Notifications" if urgent_n else f"{len(items)} Notifications",
            "summary": highlights[0] if highlights else "Recent activity summary.",
            "highlights": highlights,
        }
