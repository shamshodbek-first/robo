"""Smart Focus Calendar, Daily Discipline Habits, Tomorrow Planner, and IELTS SM-2 Vocabulary Engine."""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, datetime, timedelta
import json
import random
import re
import shutil
import sqlite3
import subprocess
import threading
import time
from pathlib import Path
from typing import Any


def _today_str(d: date | None = None) -> str:
    return (d or date.today()).isoformat()


def _tomorrow_str() -> str:
    return (date.today() + timedelta(days=1)).isoformat()


_IPA_DIGRAPHS: tuple[tuple[str, str], ...] = (
    ("tʃ", "ch"),
    ("dʒ", "j"),
    ("eɪ", "ey"),
    ("aɪ", "ay"),
    ("ɔɪ", "oy"),
    ("aʊ", "au"),
    ("oʊ", "ou"),
    ("əʊ", "ou"),
    ("ɪə", "ia"),
    ("ɛə", "ea"),
    ("ʊə", "ua"),
    ("iː", "i"),
    ("uː", "u"),
    ("ɑː", "o"),
    ("ɔː", "o"),
    ("ɜː", "er"),
)

_DEEP_WORK_SKIP_CLASSES: tuple[str, ...] = (
    "firefox",
    "chrome",
    "chromium",
    "brave",
    "vivaldi",
    "opera",
    "zen",
    "edge",
    "tor",
    "konsole",
    "kitty",
    "alacritty",
    "wezterm",
    "gnome-terminal",
    "foot",
    "code",
    "codium",
    "cursor",
    "pycharm",
    "clion",
    "okular",
    "evince",
    "zotero",
    "calibre",
    "obsidian",
    "notion",
    "libreoffice",
    "burp",
    "wireshark",
)


def parse_vocab_batch_minutes(target: str, fallback_minutes: int = 10) -> int | None:
    """Return batch duration in minutes for `vocab_batch[:N]` or `vocab_gate` targets, else None."""
    clean = (target or "").strip().lower()
    if clean.startswith("vocab_batch"):
        if ":" in clean:
            try:
                return max(1, int(clean.split(":", 1)[1]))
            except ValueError:
                pass
        return max(1, int(fallback_minutes or 10))
    if clean == "vocab_gate":
        return max(0, int(fallback_minutes or 0))
    return None


def should_suppress_vocab_popup(
    win_cls: str,
    *,
    active_timers: bool = False,
    active_focus_block: bool = False,
) -> bool:
    """Return True during active Focus timers or Reading/Algorithms/TryHackMe/Coding windows."""
    if active_timers or active_focus_block:
        return True
    low = (win_cls or "").strip().lower()
    if not low:
        return False
    return any(tok in low for tok in _DEEP_WORK_SKIP_CLASSES)


_IPA_SINGLE: dict[str, str] = {
    "ʃ": "sh",
    "ʒ": "j",
    "θ": "s",
    "ð": "z",
    "ŋ": "ng",
    "j": "y",
    "ɹ": "r",
    "r": "r",
    "w": "v",
    "ɡ": "g",
    "ɾ": "d",
    "ɚ": "er",
    "ɝ": "er",
    "æ": "a",
    "ɛ": "e",
    "ɪ": "i",
    "ʊ": "u",
    "ʌ": "a",
    "ɒ": "o",
    "ɑ": "o",
    "ɔ": "o",
    "ə": "e",
    "ᵻ": "i",
    "i": "i",
    "u": "u",
    "e": "e",
    "a": "a",
    "o": "o",
}


def build_us_pronunciation(word: str) -> str:
    """Compute General American (US) IPA + Uzbek phonetic reading via espeak-ng (-v en-us)."""
    clean = " ".join((word or "").strip().split())
    if not clean or not shutil.which("espeak-ng"):
        return ""
    try:
        res = subprocess.run(
            ["espeak-ng", "-v", "en-us", "-q", "--ipa", clean],
            capture_output=True,
            text=True,
            timeout=3,
        )
        raw_ipa = " ".join((res.stdout or "").strip().split())
    except Exception:
        return ""
    if not raw_ipa:
        return ""

    uz_words: list[str] = []
    for token in raw_ipa.split():
        s = token.replace("ˈ", "").replace("ˌ", "").replace(".", "")
        out: list[str] = []
        i = 0
        while i < len(s):
            matched = False
            for dg, rep in _IPA_DIGRAPHS:
                if s.startswith(dg, i):
                    out.append(rep)
                    i += len(dg)
                    matched = True
                    break
            if matched:
                continue
            ch = s[i]
            if ch in {"ː", "̃", "̩"}:
                i += 1
                continue
            out.append(_IPA_SINGLE.get(ch, ch))
            i += 1
        uz_words.append("".join(out))
    uz_read = " ".join(uz_words).strip()
    return f"/{raw_ipa}/  •  {uz_read}" if uz_read else f"/{raw_ipa}/"


_DEFAULT_HABITS: tuple[dict[str, Any], ...] = (
    {
        "title": "Morning Vocab Batch",
        "target_minutes": 10,
        "launch_target": "vocab_batch:10",
        "planned_time": "08:30",
        "accent": "#c084fc",
    },
    {
        "title": "TypingClub",
        "target_minutes": 15,
        "launch_target": "https://www.typingclub.com",
        "planned_time": "09:00",
        "accent": "#38bdf8",
    },
    {
        "title": "TryHackMe",
        "target_minutes": 20,
        "launch_target": "https://tryhackme.com",
        "planned_time": "19:00",
        "accent": "#34d399",
    },
    {
        "title": "Evening Vocab Batch",
        "target_minutes": 10,
        "launch_target": "vocab_batch:10",
        "planned_time": "20:30",
        "accent": "#a78bfa",
    },
)

# Starter IELTS Band 7.5-8.5 vocabulary deck with Uzbek translations & natural context sentences
_STARTER_VOCAB: tuple[tuple[str, str, str, str], ...] = (
    ("ubiquitous", "hamma joyda uchraydigan", "present or found everywhere", "Smartphones have become ubiquitous in modern classrooms."),
    ("mitigate", "yumshatmoq, kamaytirmoq", "to make something less harmful or severe", "Governments must take steps to mitigate climate change."),
    ("ephemeral", "qisqa muddatli, o'tkinchi", "lasting for a very short time", "Fame on social media is often ephemeral."),
    ("pragmatic", "amaliy, realistik", "dealing with things sensibly and realistically", "We need a pragmatic approach to solve this engineering problem."),
    ("resilient", "chidamli, tez tiklanuvchan", "able to recover quickly from difficulties", "Resilient systems continue running even when a server fails."),
    ("alleviate", "yengillashtirmoq", "to make pain or difficulty less severe", "Public transport helps alleviate traffic congestion."),
    ("scrutinize", "sinchiklab tekshirmoq", "to examine or inspect closely", "Auditors scrutinize financial records for any discrepancies."),
    ("catalyst", "turtki, tezlatuvchi omil", "an event or person causing rapid change", "High-speed internet acted as a catalyst for remote work."),
    ("ambiguous", "noaniq, ikki ma'noli", "open to more than one interpretation", "The instructions were ambiguous and confused the team."),
    ("inevitable", "muqarrar, qochib bo'lmaydigan", "certain to happen; unavoidable", "Continuous learning is inevitable in the technology industry."),
    ("coherent", "izchil, mantiqiy bog'langan", "logical and consistent", "She presented a coherent argument in her IELTS essay."),
    ("proliferate", "tez ko'paymoq, tarqalmoq", "to increase rapidly in numbers", "AI tools continue to proliferate across every profession."),
    ("detrimental", "zararli, ziyon yetkazuvchi", "tending to cause harm", "Lack of sleep has a detrimental effect on concentration."),
    ("unprecedented", "misli ko'rilmagan", "never done or known before", "The city experienced unprecedented growth over the past decade."),
    ("plausible", "ishonarli, mantiqqa to'g'ri", "seeming reasonable or probable", "He offered a plausible explanation for the network delay."),
    ("comprehensive", "keng qamrovli, to'liq", "complete and including everything important", "The report provides a comprehensive overview of security risks."),
    ("fluctuate", "o'zgarib turmoq, tebranmoq", "to rise and fall irregularly", "Currency exchange rates tend to fluctuate daily."),
    ("substantiate", "dalil bilan isbotlamoq", "to provide evidence to prove the truth", "Researchers must substantiate their claims with reliable data."),
    ("feasible", "amalga oshirsa bo'ladigan", "possible and practical to do easily", "Automating daily backups is both cheap and feasible."),
    ("exacerbate", "yanada og'irlashtirmoq", "to make a bad situation worse", "Ignoring small bugs can exacerbate system instability."),
    ("discrepancy", "tafovut, mos kelmaslik", "an unexpected difference between facts", "There was a sharp discrepancy between the plan and the result."),
    ("conducive", "qulay sharoit yaratuvchi", "making a certain outcome likely or possible", "A quiet room is conducive to deep focus and study."),
    ("meticulous", "nihoyatda sinchkov, puxta", "showing great attention to detail", "Penetration testing requires meticulous documentation."),
    ("indispensable", "ajralmas, juda zarur", "absolutely necessary", "Daily practice is indispensable for mastering touch typing."),
    ("prevalent", "keng tarqalgan", "widespread in a particular area or time", "Phishing attacks are increasingly prevalent on mobile devices."),
    ("adversity", "qiyinchilik, sinov", "difficulties or misfortune", "Great discipline is forged during moments of adversity."),
    ("allocate", "ajratmoq, taqsimlamoq", "to distribute resources or time for a purpose", "You should allocate 15 minutes every morning to focused practice."),
    ("complacent", "xotirjamlikka berilgan, beparvo", "unaware of potential dangers or smugly satisfied", "Developers cannot afford to be complacent about security."),
    ("incentive", "rag'bat, turtki", "a thing that motivates someone to do something", "Tracking daily streaks provides a strong incentive to keep going."),
    ("repercussion", "oqibat, aks ta'sir", "an unintended consequence of an action", "Skipping sleep has serious repercussions for memory retention."),
)


@dataclass
class FocusHabit:
    id: int
    title: str
    target_minutes: int
    launch_target: str
    planned_time: str
    accent: str
    active: bool
    streak: int = 0
    done_today: bool = False
    today_minutes: int = 0


class FocusCoachEngine:
    """Thread-safe SQLite store for Smart Calendar, 15m Focus Habits, and IELTS SM-2 Vocabulary."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()
        self._seed_defaults()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                PRAGMA journal_mode=WAL;

                CREATE TABLE IF NOT EXISTS focus_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS focus_habits (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    target_minutes INTEGER NOT NULL DEFAULT 15,
                    launch_target TEXT DEFAULT '',
                    planned_time TEXT DEFAULT '09:00',
                    accent TEXT DEFAULT '#38bdf8',
                    active INTEGER NOT NULL DEFAULT 1,
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS daily_plan_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    plan_date TEXT NOT NULL,
                    habit_id INTEGER DEFAULT NULL,
                    title TEXT NOT NULL,
                    duration_minutes INTEGER NOT NULL DEFAULT 15,
                    time_slot TEXT DEFAULT '09:00',
                    launch_target TEXT DEFAULT '',
                    done INTEGER NOT NULL DEFAULT 0,
                    completed_minutes INTEGER NOT NULL DEFAULT 0,
                    completed_at REAL DEFAULT NULL,
                    sort_order INTEGER NOT NULL DEFAULT 0
                );

                CREATE INDEX IF NOT EXISTS idx_plan_date ON daily_plan_items(plan_date);

                CREATE TABLE IF NOT EXISTS focus_sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    habit_id INTEGER DEFAULT NULL,
                    plan_item_id INTEGER DEFAULT NULL,
                    title TEXT NOT NULL,
                    duration_minutes INTEGER NOT NULL,
                    session_date TEXT NOT NULL,
                    completed_at REAL NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_focus_date ON focus_sessions(session_date);

                CREATE TABLE IF NOT EXISTS vocab_cards (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    word TEXT UNIQUE NOT NULL,
                    uzbek TEXT NOT NULL,
                    meaning_en TEXT DEFAULT '',
                    example TEXT DEFAULT '',
                    collocations TEXT DEFAULT '',
                    mnemonic TEXT DEFAULT '',
                    part_of_speech TEXT DEFAULT '',
                    pronunciation TEXT DEFAULT '',
                    last_user_sentence TEXT DEFAULT '',
                    topic TEXT DEFAULT 'IELTS',
                    priority INTEGER NOT NULL DEFAULT 0,
                    repetitions INTEGER NOT NULL DEFAULT 0,
                    interval_sec REAL NOT NULL DEFAULT 0.0,
                    ease_factor REAL NOT NULL DEFAULT 2.5,
                    next_due_at REAL NOT NULL,
                    lapses INTEGER NOT NULL DEFAULT 0,
                    correct_count INTEGER NOT NULL DEFAULT 0,
                    wrong_count INTEGER NOT NULL DEFAULT 0,
                    last_reviewed_at REAL DEFAULT NULL,
                    created_at REAL NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_vocab_due ON vocab_cards(next_due_at);
                """
            )
            existing_cols = {
                str(r["name"])
                for r in self._conn.execute("PRAGMA table_info(vocab_cards)").fetchall()
            }
            for col_name, col_def in (
                ("collocations", "TEXT DEFAULT ''"),
                ("mnemonic", "TEXT DEFAULT ''"),
                ("part_of_speech", "TEXT DEFAULT ''"),
                ("pronunciation", "TEXT DEFAULT ''"),
                ("last_user_sentence", "TEXT DEFAULT ''"),
                ("priority", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if col_name not in existing_cols:
                    self._conn.execute(f"ALTER TABLE vocab_cards ADD COLUMN {col_name} {col_def}")
            self._conn.commit()

    def _seed_defaults(self) -> None:
        now = time.time()
        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO focus_meta(key, value) VALUES ('vocab_gate_enabled', '0'), ('vocab_interval_minutes', '25'), ('last_gate_ts', '0')"
            )
            h_cnt = self._conn.execute("SELECT COUNT(*) FROM focus_habits").fetchone()[0]
            if h_cnt == 0:
                for idx, h in enumerate(_DEFAULT_HABITS):
                    self._conn.execute(
                        """
                        INSERT INTO focus_habits(title, target_minutes, launch_target, planned_time, accent, active, sort_order, created_at)
                        VALUES (?, ?, ?, ?, ?, 1, ?, ?)
                        """,
                        (h["title"], int(h["target_minutes"]), h["launch_target"], h["planned_time"], h["accent"], idx, now),
                    )
            self._conn.commit()
        self.ensure_day_plan(_today_str())

    def seed_starter_vocab(self) -> int:
        """Optionally load built-in starter IELTS words on explicit user request."""
        now = time.time()
        added = 0
        with self._lock:
            for idx, (word, uzbek, meaning_en, example) in enumerate(_STARTER_VOCAB):
                cur = self._conn.execute(
                    """
                    INSERT OR IGNORE INTO vocab_cards(word, uzbek, meaning_en, example, pronunciation, topic, next_due_at, created_at)
                    VALUES (?, ?, ?, ?, ?, 'IELTS', ?, ?)
                    """,
                    (word, uzbek, meaning_en, example, build_us_pronunciation(word), now + idx * 5.0, now),
                )
                added += cur.rowcount
            self._conn.commit()
        return added

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ------------------------------------------------------------------
    # Settings / Meta
    # ------------------------------------------------------------------
    def get_meta(self, key: str, default: str = "") -> str:
        with self._lock:
            row = self._conn.execute("SELECT value FROM focus_meta WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row else default

    def set_meta(self, key: str, value: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO focus_meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)),
            )
            self._conn.commit()

    def is_vocab_gate_enabled(self) -> bool:
        return self.get_meta("vocab_gate_enabled", "0") == "1"

    def set_vocab_gate_enabled(self, enabled: bool) -> None:
        self.set_meta("vocab_gate_enabled", "1" if enabled else "0")

    def is_vocab_only_priority(self) -> bool:
        return self.get_meta("vocab_only_priority", "0") == "1"

    def set_vocab_only_priority(self, enabled: bool) -> None:
        self.set_meta("vocab_only_priority", "1" if enabled else "0")

    def vocab_interval_minutes(self) -> int:
        try:
            return max(1, min(180, int(self.get_meta("vocab_interval_minutes", "25"))))
        except Exception:
            return 25

    def set_vocab_interval_minutes(self, minutes: int) -> None:
        self.set_meta("vocab_interval_minutes", str(max(1, min(180, int(minutes)))))

    def daily_goal_minutes(self) -> int:
        try:
            return max(15, min(480, int(self.get_meta("daily_goal_minutes", "60"))))
        except Exception:
            return 60

    def set_daily_goal_minutes(self, minutes: int) -> None:
        self.set_meta("daily_goal_minutes", str(max(15, min(480, int(minutes)))))

    # ------------------------------------------------------------------
    # Habits & Streaks
    # ------------------------------------------------------------------
    def add_habit(
        self,
        title: str,
        target_minutes: int = 15,
        launch_target: str = "",
        planned_time: str = "18:00",
        accent: str = "#38bdf8",
    ) -> int:
        now = time.time()
        clean = title.strip()
        if not clean:
            raise ValueError("Habit title is required.")
        with self._lock:
            max_ord = self._conn.execute("SELECT COALESCE(MAX(sort_order), 0) FROM focus_habits").fetchone()[0]
            cur = self._conn.execute(
                """
                INSERT INTO focus_habits(title, target_minutes, launch_target, planned_time, accent, active, sort_order, created_at)
                VALUES (?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (clean, max(5, int(target_minutes)), launch_target.strip(), planned_time.strip() or "18:00", accent, int(max_ord) + 1, now),
            )
            hid = int(cur.lastrowid)
            self._conn.commit()
        self.ensure_day_plan(_today_str())
        return hid

    def delete_habit(self, habit_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM focus_habits WHERE id = ?", (int(habit_id),))
            self._conn.execute("DELETE FROM daily_plan_items WHERE habit_id = ? AND done = 0", (int(habit_id),))
            self._conn.commit()
            return cur.rowcount > 0

    def _compute_streak_for_dates(self, completed_dates: set[str]) -> int:
        if not completed_dates:
            return 0
        cursor = date.today()
        if cursor.isoformat() not in completed_dates:
            cursor = cursor - timedelta(days=1)
        streak = 0
        while cursor.isoformat() in completed_dates:
            streak += 1
            cursor = cursor - timedelta(days=1)
        return streak

    def get_habit_streak(self, habit_id: int) -> int:
        with self._lock:
            rows = self._conn.execute(
                "SELECT DISTINCT session_date FROM focus_sessions WHERE habit_id = ?",
                (int(habit_id),),
            ).fetchall()
        return self._compute_streak_for_dates({r["session_date"] for r in rows})

    def get_overall_streak(self) -> int:
        with self._lock:
            rows = self._conn.execute("SELECT DISTINCT session_date FROM focus_sessions").fetchall()
        return self._compute_streak_for_dates({r["session_date"] for r in rows})

    def list_habits(self) -> list[FocusHabit]:
        today = _today_str()
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM focus_habits WHERE active = 1 ORDER BY sort_order ASC, id ASC"
            ).fetchall()
            sess_rows = self._conn.execute(
                "SELECT habit_id, COALESCE(SUM(duration_minutes), 0) AS mins FROM focus_sessions WHERE session_date = ? GROUP BY habit_id",
                (today,),
            ).fetchall()
            done_map = {r["habit_id"]: int(r["mins"]) for r in sess_rows if r["habit_id"] is not None}
        out: list[FocusHabit] = []
        for r in rows:
            hid = int(r["id"])
            mins = done_map.get(hid, 0)
            out.append(
                FocusHabit(
                    id=hid,
                    title=str(r["title"]),
                    target_minutes=int(r["target_minutes"]),
                    launch_target=str(r["launch_target"] or ""),
                    planned_time=str(r["planned_time"] or "09:00"),
                    accent=str(r["accent"] or "#38bdf8"),
                    active=bool(r["active"]),
                    streak=self.get_habit_streak(hid),
                    done_today=mins >= int(r["target_minutes"]),
                    today_minutes=mins,
                )
            )
        return out

    # ------------------------------------------------------------------
    # Daily & Tomorrow Plan + Monthly Heatmap
    # ------------------------------------------------------------------
    def ensure_day_plan(self, plan_date: str | None = None) -> list[dict[str, Any]]:
        target_d = plan_date or _today_str()
        with self._lock:
            habits = self._conn.execute(
                "SELECT * FROM focus_habits WHERE active = 1 ORDER BY sort_order ASC, id ASC"
            ).fetchall()
            existing_hids = {
                int(r["habit_id"])
                for r in self._conn.execute(
                    "SELECT habit_id FROM daily_plan_items WHERE plan_date = ? AND habit_id IS NOT NULL",
                    (target_d,),
                ).fetchall()
            }
            for h in habits:
                hid = int(h["id"])
                if hid not in existing_hids:
                    self._conn.execute(
                        """
                        INSERT INTO daily_plan_items(plan_date, habit_id, title, duration_minutes, time_slot, launch_target, done, completed_minutes, sort_order)
                        VALUES (?, ?, ?, ?, ?, ?, 0, 0, ?)
                        """,
                        (
                            target_d,
                            hid,
                            str(h["title"]),
                            int(h["target_minutes"]),
                            str(h["planned_time"] or "09:00"),
                            str(h["launch_target"] or ""),
                            int(h["sort_order"]),
                        ),
                    )
            self._conn.commit()
        return self.list_day_plan(target_d)

    def list_day_plan(self, plan_date: str | None = None) -> list[dict[str, Any]]:
        target_d = plan_date or _today_str()
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT p.*, h.accent
                FROM daily_plan_items p
                LEFT JOIN focus_habits h ON p.habit_id = h.id
                WHERE p.plan_date = ?
                ORDER BY p.done ASC, p.time_slot ASC, p.sort_order ASC, p.id ASC
                """,
                (target_d,),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            hid = int(r["habit_id"]) if r["habit_id"] is not None else None
            out.append(
                {
                    "id": int(r["id"]),
                    "plan_date": str(r["plan_date"]),
                    "habit_id": hid,
                    "title": str(r["title"]),
                    "duration_minutes": int(r["duration_minutes"]),
                    "time_slot": str(r["time_slot"] or "09:00"),
                    "launch_target": str(r["launch_target"] or ""),
                    "done": bool(r["done"]),
                    "completed_minutes": int(r["completed_minutes"]),
                    "accent": str(r["accent"] or "#38bdf8"),
                    "streak": self.get_habit_streak(hid) if hid is not None else 0,
                }
            )
        return out

    def add_plan_item(
        self,
        plan_date: str,
        title: str,
        duration_minutes: int = 15,
        time_slot: str = "18:00",
        launch_target: str = "",
        habit_id: int | None = None,
    ) -> int:
        clean = title.strip()
        if not clean:
            raise ValueError("Task title cannot be empty.")
        with self._lock:
            max_ord = self._conn.execute(
                "SELECT COALESCE(MAX(sort_order), 0) FROM daily_plan_items WHERE plan_date = ?",
                (plan_date,),
            ).fetchone()[0]
            cur = self._conn.execute(
                """
                INSERT INTO daily_plan_items(plan_date, habit_id, title, duration_minutes, time_slot, launch_target, done, completed_minutes, sort_order)
                VALUES (?, ?, ?, ?, ?, ?, 0, 0, ?)
                """,
                (
                    plan_date,
                    habit_id,
                    clean,
                    max(5, int(duration_minutes)),
                    time_slot.strip() or "18:00",
                    launch_target.strip(),
                    int(max_ord) + 1,
                ),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def toggle_plan_done(self, item_id: int, done: bool | None = None) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM daily_plan_items WHERE id = ?", (int(item_id),)).fetchone()
            if not row:
                return None
            new_done = (not bool(row["done"])) if done is None else bool(done)
            now = time.time()
            comp_min = int(row["duration_minutes"]) if new_done else 0
            self._conn.execute(
                "UPDATE daily_plan_items SET done = ?, completed_minutes = ?, completed_at = ? WHERE id = ?",
                (1 if new_done else 0, comp_min, now if new_done else None, int(item_id)),
            )
            if new_done and row["plan_date"] == _today_str():
                # Ensure manual check-off also counts toward today's streak if no session logged yet
                has_sess = self._conn.execute(
                    "SELECT COUNT(*) FROM focus_sessions WHERE plan_item_id = ? AND session_date = ?",
                    (int(item_id), str(row["plan_date"])),
                ).fetchone()[0]
                if has_sess == 0:
                    self._conn.execute(
                        """
                        INSERT INTO focus_sessions(habit_id, plan_item_id, title, duration_minutes, session_date, completed_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (row["habit_id"], int(item_id), str(row["title"]), int(row["duration_minutes"]), str(row["plan_date"]), now),
                    )
            self._conn.commit()
        return {"id": int(item_id), "done": new_done}

    def delete_plan_item(self, item_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM daily_plan_items WHERE id = ?", (int(item_id),))
            self._conn.commit()
            return cur.rowcount > 0

    def update_plan_item(
        self,
        item_id: int,
        title: str | None = None,
        duration_minutes: int | None = None,
        time_slot: str | None = None,
        launch_target: str | None = None,
    ) -> bool:
        with self._lock:
            row = self._conn.execute("SELECT * FROM daily_plan_items WHERE id = ?", (int(item_id),)).fetchone()
            if not row:
                return False
            new_title = title.strip() if (title is not None and title.strip()) else str(row["title"])
            new_mins = max(5, int(duration_minutes)) if duration_minutes is not None else int(row["duration_minutes"])
            new_slot = time_slot.strip() if (time_slot is not None and time_slot.strip()) else str(row["time_slot"])
            new_url = launch_target.strip() if launch_target is not None else str(row["launch_target"] or "")
            self._conn.execute(
                """
                UPDATE daily_plan_items
                SET title = ?, duration_minutes = ?, time_slot = ?, launch_target = ?
                WHERE id = ?
                """,
                (new_title, new_mins, new_slot, new_url, int(item_id)),
            )
            self._conn.commit()
            return True

    def get_week_overview(self, ref_date_iso: str | None = None) -> list[dict[str, Any]]:
        """Return Monday..Sunday activity overview around ref_date_iso."""
        try:
            ref = date.fromisoformat(ref_date_iso) if ref_date_iso else date.today()
        except Exception:
            ref = date.today()
        monday = ref - timedelta(days=ref.weekday())
        days = [(monday + timedelta(days=i)) for i in range(7)]
        start_s, end_s = days[0].isoformat(), days[-1].isoformat()
        with self._lock:
            sess_rows = self._conn.execute(
                "SELECT session_date, COALESCE(SUM(duration_minutes), 0) AS mins FROM focus_sessions WHERE session_date BETWEEN ? AND ? GROUP BY session_date",
                (start_s, end_s),
            ).fetchall()
            plan_rows = self._conn.execute(
                "SELECT plan_date, COUNT(*) AS planned, COALESCE(SUM(done), 0) AS done_cnt FROM daily_plan_items WHERE plan_date BETWEEN ? AND ? GROUP BY plan_date",
                (start_s, end_s),
            ).fetchall()
        sess_map = {str(r["session_date"]): int(r["mins"]) for r in sess_rows}
        plan_map = {str(r["plan_date"]): (int(r["planned"]), int(r["done_cnt"])) for r in plan_rows}
        goal = self.daily_goal_minutes()
        out: list[dict[str, Any]] = []
        today_s = _today_str()
        for d in days:
            ds = d.isoformat()
            mins = sess_map.get(ds, 0)
            planned, done_cnt = plan_map.get(ds, (0, 0))
            out.append(
                {
                    "date": ds,
                    "day": d.day,
                    "weekday": d.strftime("%a")[:2],
                    "is_today": ds == today_s,
                    "minutes": mins,
                    "planned": planned,
                    "done": done_cnt,
                    "ratio": min(1.0, (mins / float(goal)) if goal > 0 else 0.0),
                }
            )
        return out

    def plan_tomorrow(self, carry_unfinished: bool = True) -> list[dict[str, Any]]:
        tmrw = _tomorrow_str()
        today = _today_str()
        self.ensure_day_plan(tmrw)
        if carry_unfinished:
            with self._lock:
                unfinished = self._conn.execute(
                    "SELECT * FROM daily_plan_items WHERE plan_date = ? AND done = 0 AND habit_id IS NULL",
                    (today,),
                ).fetchall()
                existing_titles = {
                    str(r["title"]).lower()
                    for r in self._conn.execute(
                        "SELECT title FROM daily_plan_items WHERE plan_date = ?",
                        (tmrw,),
                    ).fetchall()
                }
                for item in unfinished:
                    t_low = str(item["title"]).lower()
                    if t_low not in existing_titles:
                        self._conn.execute(
                            """
                            INSERT INTO daily_plan_items(plan_date, habit_id, title, duration_minutes, time_slot, launch_target, done, completed_minutes, sort_order)
                            VALUES (?, NULL, ?, ?, ?, ?, 0, 0, 99)
                            """,
                            (tmrw, str(item["title"]), int(item["duration_minutes"]), str(item["time_slot"]), str(item["launch_target"] or "")),
                        )
                self._conn.commit()
        return self.list_day_plan(tmrw)

    def record_focus_session(
        self,
        title: str,
        duration_minutes: int,
        habit_id: int | None = None,
        plan_item_id: int | None = None,
        session_date: str | None = None,
    ) -> dict[str, Any]:
        s_date = session_date or _today_str()
        now = time.time()
        mins = max(1, int(duration_minutes))
        with self._lock:
            if plan_item_id is None and habit_id is not None:
                match = self._conn.execute(
                    "SELECT id FROM daily_plan_items WHERE plan_date = ? AND habit_id = ? LIMIT 1",
                    (s_date, int(habit_id)),
                ).fetchone()
                if match:
                    plan_item_id = int(match["id"])
            elif plan_item_id is None:
                match = self._conn.execute(
                    "SELECT id, habit_id FROM daily_plan_items WHERE plan_date = ? AND LOWER(title) = LOWER(?) LIMIT 1",
                    (s_date, title.strip()),
                ).fetchone()
                if match:
                    plan_item_id = int(match["id"])
                    if habit_id is None and match["habit_id"] is not None:
                        habit_id = int(match["habit_id"])

            self._conn.execute(
                """
                INSERT INTO focus_sessions(habit_id, plan_item_id, title, duration_minutes, session_date, completed_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (habit_id, plan_item_id, title.strip(), mins, s_date, now),
            )
            if plan_item_id is not None:
                self._conn.execute(
                    """
                    UPDATE daily_plan_items
                    SET completed_minutes = completed_minutes + ?,
                        done = CASE WHEN (completed_minutes + ?) >= duration_minutes THEN 1 ELSE done END,
                        completed_at = COALESCE(completed_at, ?)
                    WHERE id = ?
                    """,
                    (mins, mins, now, int(plan_item_id)),
                )
            self._conn.commit()
        return {"ok": True, "title": title, "minutes": mins, "streak": self.get_overall_streak()}

    def today_summary(self) -> dict[str, Any]:
        today = _today_str()
        plan = self.ensure_day_plan(today)
        done_count = sum(1 for item in plan if item["done"])
        planned_min = sum(int(item["duration_minutes"]) for item in plan)
        with self._lock:
            done_min_row = self._conn.execute(
                "SELECT COALESCE(SUM(duration_minutes), 0) AS total FROM focus_sessions WHERE session_date = ?",
                (today,),
            ).fetchone()
        done_min = int(done_min_row["total"]) if done_min_row else 0
        return {
            "date": today,
            "done_tasks": done_count,
            "total_tasks": len(plan),
            "done_minutes": done_min,
            "planned_minutes": planned_min,
            "overall_streak": self.get_overall_streak(),
        }

    def get_month_heatmap(self, year: int, month: int) -> dict[int, dict[str, Any]]:
        days_in_month = calendar.monthrange(year, month)[1]
        prefix = f"{year:04d}-{month:02d}-"
        with self._lock:
            sess_rows = self._conn.execute(
                "SELECT session_date, COALESCE(SUM(duration_minutes), 0) AS mins, COUNT(*) AS cnt FROM focus_sessions WHERE session_date LIKE ? GROUP BY session_date",
                (f"{prefix}%",),
            ).fetchall()
            plan_rows = self._conn.execute(
                "SELECT plan_date, COUNT(*) AS planned, SUM(done) AS done_cnt FROM daily_plan_items WHERE plan_date LIKE ? GROUP BY plan_date",
                (f"{prefix}%",),
            ).fetchall()
        sess_map = {str(r["session_date"]): (int(r["mins"]), int(r["cnt"])) for r in sess_rows}
        plan_map = {str(r["plan_date"]): (int(r["planned"]), int(r["done_cnt"] or 0)) for r in plan_rows}
        out: dict[int, dict[str, Any]] = {}
        for day in range(1, days_in_month + 1):
            ds = f"{prefix}{day:02d}"
            mins, sess_cnt = sess_map.get(ds, (0, 0))
            planned, done_cnt = plan_map.get(ds, (0, 0))
            if planned > 0:
                ratio = min(1.0, done_cnt / float(planned))
            elif mins > 0:
                ratio = min(1.0, mins / 45.0)
            else:
                ratio = 0.0
            out[day] = {
                "date": ds,
                "minutes": mins,
                "sessions": sess_cnt,
                "planned": planned,
                "done": done_cnt,
                "ratio": ratio,
            }
        return out

    # ------------------------------------------------------------------
    # IELTS Spaced Repetition (SM-2) Vocabulary Gate
    # ------------------------------------------------------------------
    def add_vocab_card(
        self,
        word: str,
        uzbek: str,
        meaning_en: str = "",
        example: str = "",
        topic: str = "My Deck",
        collocations: str = "",
        mnemonic: str = "",
        part_of_speech: str = "",
        pronunciation: str = "",
    ) -> dict[str, Any]:
        clean_w = word.strip()
        clean_uz = uzbek.strip()
        if not clean_w or not clean_uz:
            return {"ok": False, "error": "Word and Uzbek meaning are required."}
        pron = pronunciation.strip() or build_us_pronunciation(clean_w)
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO vocab_cards(word, uzbek, meaning_en, example, collocations, mnemonic, part_of_speech, pronunciation, topic, next_due_at, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(word) DO UPDATE SET
                    uzbek = CASE WHEN excluded.uzbek NOT IN ('', '(tarjima kutilmoqda)') THEN excluded.uzbek ELSE vocab_cards.uzbek END,
                    meaning_en = CASE WHEN excluded.meaning_en != '' THEN excluded.meaning_en ELSE vocab_cards.meaning_en END,
                    example = CASE WHEN excluded.example != '' THEN excluded.example ELSE vocab_cards.example END,
                    collocations = CASE WHEN excluded.collocations != '' THEN excluded.collocations ELSE vocab_cards.collocations END,
                    mnemonic = CASE WHEN excluded.mnemonic != '' THEN excluded.mnemonic ELSE vocab_cards.mnemonic END,
                    part_of_speech = CASE WHEN excluded.part_of_speech != '' THEN excluded.part_of_speech ELSE vocab_cards.part_of_speech END,
                    pronunciation = CASE WHEN excluded.pronunciation != '' THEN excluded.pronunciation ELSE vocab_cards.pronunciation END,
                    topic = CASE WHEN excluded.topic != '' THEN excluded.topic ELSE vocab_cards.topic END
                """,
                (
                    clean_w,
                    clean_uz,
                    meaning_en.strip(),
                    example.strip(),
                    collocations.strip(),
                    mnemonic.strip(),
                    part_of_speech.strip(),
                    pron,
                    topic.strip() or "My Deck",
                    now,
                    now,
                ),
            )
            self._conn.commit()
        return {"ok": True, "word": clean_w}

    @staticmethod
    def _parse_vocab_lines(raw_text: str) -> list[tuple[str, str]]:
        """Parse line-by-line words with optional translations ('word' or 'word - uzbek')."""
        items: list[tuple[str, str]] = []
        seen: set[str] = set()
        for raw_line in raw_text.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            line = re.sub(r"^(?:\d+[.)]\s*|[-*•]+\s+)", "", line).strip()
            if not line:
                continue
            word_part = line
            uz_part = ""
            for sep in (" — ", " - ", " : ", " = ", " | ", "\t"):
                if sep in line:
                    left, right = line.split(sep, 1)
                    if left.strip():
                        word_part = left.strip()
                        uz_part = right.strip()
                    break
            key = word_part.lower()
            if key and key not in seen:
                seen.add(key)
                items.append((word_part, uz_part))
        return items

    def enrich_vocab_words(
        self,
        apple_suite: Any,
        entries: list[tuple[str, str]],
        topic: str = "My Deck",
    ) -> dict[str, Any]:
        """Use Gemini Flash to build rich study cards (Uzbek meaning, definition, collocations, example, mnemonic)."""
        if not entries:
            return {"ok": True, "enriched": []}
        if apple_suite is None:
            return {"ok": False, "error": "AI engine unavailable", "enriched": []}

        enriched_all: list[dict[str, str]] = []
        chunk_size = 15
        for start in range(0, len(entries), chunk_size):
            chunk = entries[start : start + chunk_size]
            lines = "\n".join(
                f"- {w}" + (f" (user hint meaning: {uz})" if uz else "")
                for w, uz in chunk
            )
            prompt = (
                "You are an elite American English (General American / US) & IELTS Band 8.5 vocabulary coach for an Uzbek learner.\n"
                "CRITICAL RULE: Teach EVERY word with its MOST COMMON natural English COLLOCATION / CHUNK (not isolated word alone!), "
                "because learners remember and use chunks fluently in IELTS Speaking & Writing.\n"
                "Rules:\n"
                "- Return ONLY a strict JSON array (no markdown outside JSON).\n"
                "- Each object must contain exact keys:\n"
                '  "word": exact input word/phrase,\n'
                '  "part_of_speech": short POS like "verb", "adj", "noun", "adv", or "phrase",\n'
                '  "pronunciation": STRICT General American (US) IPA + clear Uzbek Latin phonetic reading '
                '(e.g. for "take": "/teɪk/  •  teyk", for "schedule": "/ˈskedʒ.uːl/  •  skejul", for "water": "/ˈwɔː.t̬ər/  •  voder"). NEVER UK pronunciation,\n'
                '  "collocations": 3 MOST COMMON everyday/IELTS collocations with short Uzbek meaning in parentheses, '
                'putting the #1 most common chunk FIRST (e.g. for "take": "take into account (hisobga olmoq), take action (chora ko\'rmoq), take place (sodir bo\'lmoq)"),\n'
                '  "uzbek": clear Uzbek meaning matching its main chunk usage (e.g. "olmoq; (birikmada: hisobga olmoq / chora ko\'rmoq)"),\n'
                '  "meaning_en": simple clear English definition (under 14 words),\n'
                '  "example": one crisp natural IELTS sentence USING THE #1 MOST COMMON COLLOCATION with the exact target word,\n'
                '  "mnemonic": short memorable Uzbek association tip (1 short sentence).\n\n'
                f"Words:\n{lines}"
            )
            ok, payload = apple_suite._generate([{"text": prompt}], fast_mode=True)
            if not ok:
                return {"ok": False, "error": payload.get("error", "AI enrichment failed"), "enriched": enriched_all}
            raw_txt = "\n".join(p.get("text", "") for p in payload.get("parts", []) if p.get("text")).strip()
            m = re.search(r"\[.*\]", raw_txt, re.S)
            if not m:
                continue
            try:
                parsed = json.loads(m.group(0))
            except Exception:
                continue
            for it in parsed:
                if not isinstance(it, dict):
                    continue
                w = str(it.get("word") or "").strip()
                uz = str(it.get("uzbek") or "").strip()
                if not w or not uz:
                    continue
                row = {
                    "word": w,
                    "uzbek": uz,
                    "part_of_speech": str(it.get("part_of_speech") or "").strip(),
                    "pronunciation": str(it.get("pronunciation") or "").strip(),
                    "meaning_en": str(it.get("meaning_en") or "").strip(),
                    "collocations": str(it.get("collocations") or "").strip(),
                    "example": str(it.get("example") or "").strip(),
                    "mnemonic": str(it.get("mnemonic") or "").strip(),
                }
                self.add_vocab_card(
                    row["word"],
                    row["uzbek"],
                    meaning_en=row["meaning_en"],
                    example=row["example"],
                    topic=topic,
                    collocations=row["collocations"],
                    mnemonic=row["mnemonic"],
                    part_of_speech=row["part_of_speech"],
                    pronunciation=row["pronunciation"],
                )
                enriched_all.append(row)
        return {"ok": True, "enriched": enriched_all, "count": len(enriched_all)}

    def import_vocab_lines(
        self,
        raw_text: str,
        apple_suite: Any = None,
        topic: str = "My Deck",
    ) -> dict[str, Any]:
        """Import line-by-line words (with or without translations) and auto-enrich missing fields via AI."""
        entries = self._parse_vocab_lines(raw_text)
        if not entries:
            return {"ok": False, "error": "Kamida bitta so'z kiriting.", "added": 0, "ai_enriched": 0}

        ai_enriched = 0
        ai_error = ""
        enriched_words: set[str] = set()
        if apple_suite is not None and getattr(apple_suite, "api_key", ""):
            ai_res = self.enrich_vocab_words(apple_suite, entries, topic=topic)
            if ai_res.get("ok"):
                for r in ai_res.get("enriched", []):
                    enriched_words.add(r["word"].lower())
                ai_enriched = len(enriched_words)
            else:
                ai_error = str(ai_res.get("error") or "")

        added = ai_enriched
        for w, uz in entries:
            if w.lower() in enriched_words:
                continue
            fallback_uz = uz if uz else "(tarjima kutilmoqda)"
            res = self.add_vocab_card(w, fallback_uz, topic=topic)
            if res.get("ok"):
                added += 1

        return {
            "ok": True,
            "added": added,
            "ai_enriched": ai_enriched,
            "pending_enrichment": max(0, added - ai_enriched),
            "ai_error": ai_error,
        }

    def enrich_pending_vocab(self, apple_suite: Any, limit: int = 100) -> dict[str, Any]:
        """Enrich any vocab cards missing collocations, Uzbek translation, US pronunciation, examples, or mnemonics."""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT word, uzbek, topic FROM vocab_cards
                WHERE uzbek = '(tarjima kutilmoqda)' OR example = '' OR mnemonic = '' OR pronunciation = '' OR collocations = ''
                ORDER BY id DESC LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        if not rows:
            return {"ok": True, "count": 0, "message": "Hamma so'zlar allaqachon to'liq boyitilgan."}
        entries = [(str(r["word"]), "" if str(r["uzbek"]) == "(tarjima kutilmoqda)" else str(r["uzbek"])) for r in rows]
        return self.enrich_vocab_words(apple_suite, entries, topic=str(rows[0]["topic"] or "My Deck"))

    def delete_vocab_card(self, card_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM vocab_cards WHERE id = ?", (int(card_id),))
            self._conn.commit()
            return cur.rowcount > 0

    def get_vocab_card_by_id(self, card_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM vocab_cards WHERE id = ?", (int(card_id),)).fetchone()
        if row is None:
            return None
        d = dict(row)
        d.setdefault("priority", 0)
        if not d.get("pronunciation"):
            d["pronunciation"] = build_us_pronunciation(str(d["word"]))
        return d

    def set_vocab_priority(self, card_id: int, priority: int) -> bool:
        val = 1 if int(priority) > 0 else 0
        now = time.time()
        with self._lock:
            if val > 0:
                # Marked as hard/unknown: bring forward immediately into due queue
                cur = self._conn.execute(
                    "UPDATE vocab_cards SET priority = 1, repetitions = 0, next_due_at = MIN(next_due_at, ?) WHERE id = ?",
                    (now, int(card_id)),
                )
            else:
                cur = self._conn.execute(
                    "UPDATE vocab_cards SET priority = 0 WHERE id = ?",
                    (int(card_id),),
                )
            self._conn.commit()
            return cur.rowcount > 0

    def mark_vocab_known(self, card_id: int, now: float | None = None) -> dict[str, Any] | None:
        """Mark word as already known so it moves cleanly out of the immediate queue (7 days)."""
        t = time.time() if now is None else now
        with self._lock:
            row = self._conn.execute("SELECT * FROM vocab_cards WHERE id = ?", (int(card_id),)).fetchone()
            if row is None:
                return None
            reps = max(3, int(row["repetitions"]) + 1)
            interval = 7 * 86400.0
            next_due = t + interval
            self._conn.execute(
                """
                UPDATE vocab_cards
                SET priority = 0, repetitions = ?, interval_sec = ?, next_due_at = ?,
                    correct_count = correct_count + 1, last_reviewed_at = ?
                WHERE id = ?
                """,
                (reps, interval, next_due, t, int(card_id)),
            )
            self._conn.commit()
        return {
            "card_id": int(card_id),
            "word": str(row["word"]),
            "repetitions": reps,
            "interval_sec": interval,
            "next_due_at": next_due,
            "known": True,
        }

    def list_vocab_cards(self, search: str = "", limit: int = 200) -> list[dict[str, Any]]:
        q = f"%{search.strip()}%"
        with self._lock:
            if search.strip():
                rows = self._conn.execute(
                    """
                    SELECT * FROM vocab_cards
                    WHERE word LIKE ? OR uzbek LIKE ? OR meaning_en LIKE ?
                    ORDER BY priority DESC, next_due_at ASC, id DESC LIMIT ?
                    """,
                    (q, q, q, int(limit)),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM vocab_cards ORDER BY priority DESC, next_due_at ASC, id DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()
        now = time.time()
        return [
            {
                "id": int(r["id"]),
                "word": str(r["word"]),
                "uzbek": str(r["uzbek"]),
                "meaning_en": str(r["meaning_en"] or ""),
                "example": str(r["example"] or ""),
                "collocations": str(r["collocations"] or "") if "collocations" in r.keys() else "",
                "mnemonic": str(r["mnemonic"] or "") if "mnemonic" in r.keys() else "",
                "part_of_speech": str(r["part_of_speech"] or "") if "part_of_speech" in r.keys() else "",
                "pronunciation": str(r["pronunciation"] or "") if "pronunciation" in r.keys() else "",
                "last_user_sentence": str(r["last_user_sentence"] or "") if "last_user_sentence" in r.keys() else "",
                "topic": str(r["topic"] or "IELTS"),
                "priority": int(r["priority"]) if "priority" in r.keys() else 0,
                "repetitions": int(r["repetitions"]),
                "interval_sec": float(r["interval_sec"]),
                "due": float(r["next_due_at"]) <= now,
                "next_due_at": float(r["next_due_at"]),
                "correct_count": int(r["correct_count"]),
                "wrong_count": int(r["wrong_count"]),
            }
            for r in rows
        ]

    def vocab_stats(self, now: float | None = None) -> dict[str, int]:
        t = time.time() if now is None else now
        today_start = datetime.combine(date.today(), datetime.min.time()).timestamp()
        with self._lock:
            total = self._conn.execute("SELECT COUNT(*) FROM vocab_cards").fetchone()[0]
            due = self._conn.execute("SELECT COUNT(*) FROM vocab_cards WHERE next_due_at <= ?", (t,)).fetchone()[0]
            mastered = self._conn.execute("SELECT COUNT(*) FROM vocab_cards WHERE repetitions >= 3").fetchone()[0]
            priority_cnt = self._conn.execute("SELECT COUNT(*) FROM vocab_cards WHERE priority > 0").fetchone()[0]
            rev_today = self._conn.execute(
                "SELECT COUNT(*) FROM vocab_cards WHERE last_reviewed_at >= ?",
                (today_start,),
            ).fetchone()[0]
        return {
            "total": int(total),
            "due": int(due),
            "mastered": int(mastered),
            "priority": int(priority_cnt),
            "reviewed_today": int(rev_today),
        }

    def get_due_vocab_card(
        self,
        allow_ahead: bool = False,
        now: float | None = None,
        exclude_ids: set[int] | None = None,
        only_priority: bool | None = None,
    ) -> dict[str, Any] | None:
        t = time.time() if now is None else now
        use_only_prio = self.is_vocab_only_priority() if only_priority is None else bool(only_priority)
        excl = {int(x) for x in (exclude_ids or set())}

        with self._lock:
            has_prio = self._conn.execute("SELECT 1 FROM vocab_cards WHERE priority > 0 LIMIT 1").fetchone() is not None
            prio_clause = "AND priority > 0" if (use_only_prio and has_prio) else ""
            excl_clause = f"AND id NOT IN ({','.join('?' for _ in excl)})" if excl else ""
            excl_params = tuple(excl)

            row = self._conn.execute(
                f"SELECT * FROM vocab_cards WHERE next_due_at <= ? {prio_clause} {excl_clause} "
                "ORDER BY priority DESC, repetitions ASC, next_due_at ASC, id ASC LIMIT 1",
                (t, *excl_params),
            ).fetchone()
            if row is None and excl:
                # Fall back without exclude_ids if all due cards were seen in this session
                row = self._conn.execute(
                    f"SELECT * FROM vocab_cards WHERE next_due_at <= ? {prio_clause} "
                    "ORDER BY priority DESC, repetitions ASC, next_due_at ASC, id ASC LIMIT 1",
                    (t,),
                ).fetchone()
            if row is None and allow_ahead:
                row = self._conn.execute(
                    f"SELECT * FROM vocab_cards WHERE 1=1 {prio_clause} {excl_clause} "
                    "ORDER BY priority DESC, repetitions ASC, next_due_at ASC, id ASC LIMIT 1",
                    excl_params,
                ).fetchone()
                if row is None and excl:
                    row = self._conn.execute(
                        f"SELECT * FROM vocab_cards WHERE 1=1 {prio_clause} "
                        "ORDER BY priority DESC, repetitions ASC, next_due_at ASC, id ASC LIMIT 1",
                    ).fetchone()
        if row is None:
            return None
        d = dict(row)
        d.setdefault("priority", 0)
        if not d.get("pronunciation"):
            d["pronunciation"] = build_us_pronunciation(str(d["word"]))
        return d

    @staticmethod
    def _edit_distance_one(a: str, b: str) -> bool:
        a, b = a.lower(), b.lower()
        if a == b:
            return False
        if abs(len(a) - len(b)) > 1:
            return False
        if len(a) == len(b):
            return sum(ch1 != ch2 for ch1, ch2 in zip(a, b)) == 1
        shorter, longer = (a, b) if len(a) < len(b) else (b, a)
        i = j = diffs = 0
        while i < len(shorter) and j < len(longer):
            if shorter[i] != longer[j]:
                diffs += 1
                if diffs > 1:
                    return False
                j += 1
            else:
                i += 1
                j += 1
        return True

    def build_vocab_challenge(self, card: dict[str, Any]) -> dict[str, Any]:
        """Build cognitive Active Recall challenge (Learn -> Cloze Typing -> Free Sentence Production)."""
        word = str(card["word"]).strip()
        example = str(card.get("example") or "").strip()
        if example:
            pat = re.compile(rf"\b{re.escape(word)}\w*\b", re.I)
            cloze = pat.sub("______", example, count=1)
            if "______" not in cloze:
                cloze = f"{example}  (______ )"
        else:
            cloze = f"Type the English word matching this meaning: {card.get('uzbek', '')}"

        with self._lock:
            distractors = [
                str(r["word"])
                for r in self._conn.execute(
                    "SELECT word FROM vocab_cards WHERE LOWER(word) != LOWER(?) ORDER BY RANDOM() LIMIT 3",
                    (word,),
                ).fetchall()
            ]
        options = [word, *distractors]
        random.shuffle(options)

        collocations = str(card.get("collocations") or "").strip()
        primary_chunk = ""
        collocation_cue = ""
        if collocations:
            first_col = collocations.split(",")[0].strip()
            clean_col = re.sub(r"\([^)]*\)", "", first_col).strip()
            if clean_col:
                primary_chunk = clean_col
                pat_c = re.compile(rf"\b{re.escape(word)}\w*\b", re.I)
                masked_chunk = pat_c.sub("______", clean_col, count=1)
                collocation_cue = masked_chunk if "______" in masked_chunk else f"{clean_col} ({word[0]}...)"

        reps = int(card.get("repetitions") or 0)
        c_cnt = int(card.get("correct_count") or 0)
        if reps == 0 and c_cnt == 0:
            stage_mode = "learn"
        elif reps >= 2:
            stage_mode = "production"
        else:
            stage_mode = "cloze_type"

        letters = [f"{ch}" if (i == 0 or ch == " ") else "_" for i, ch in enumerate(word)]
        hint = f"{' '.join(letters)}  ({len(word)})"
        hint2_chars = [
            f"{ch}" if (i < 2 or i == len(word) - 1 or ch == " ") else "_"
            for i, ch in enumerate(word)
        ]
        hint2 = f"{' '.join(hint2_chars)}  ({len(word)})"
        return {
            "card_id": int(card["id"]),
            "word": word,
            "uzbek": str(card.get("uzbek") or ""),
            "meaning_en": str(card.get("meaning_en") or ""),
            "collocations": collocations,
            "primary_chunk": primary_chunk,
            "collocation_cue": collocation_cue,
            "mnemonic": str(card.get("mnemonic") or ""),
            "part_of_speech": str(card.get("part_of_speech") or ""),
            "pronunciation": str(card.get("pronunciation") or "") or build_us_pronunciation(word),
            "example": example,
            "cloze": cloze,
            "options": options,
            "hint": hint,
            "hint_strong": hint2,
            "stage_mode": stage_mode,
            "repetitions": reps,
            "priority": int(card.get("priority") or 0),
        }

    def check_recall_answer(
        self,
        card: dict[str, Any],
        user_input: str,
        apple_suite: Any = None,
    ) -> dict[str, Any]:
        """Evaluate typed word, typed common collocation chunk, OR original user-written sentence."""
        guess = " ".join((user_input or "").strip().split())
        target = str(card["word"]).strip()
        if not guess:
            return {"ok": False, "almost": False, "reason": "Enter the target word or collocation."}

        if guess.lower() == target.lower():
            chunk = str(card.get("primary_chunk") or "").strip()
            msg = f"✓ Exact match: '{target}'!" + (f"  (Collocation: {chunk})" if chunk and chunk.lower() != target.lower() else "")
            return {"ok": True, "mode": "word", "feedback": msg}

        # Accept typing the whole common collocation chunk (e.g. 'take into account')
        colls_raw = str(card.get("collocations") or "")
        for part in colls_raw.split(","):
            clean_c = " ".join(re.sub(r"\([^)]*\)", "", part).strip().split())
            if clean_c and guess.lower() == clean_c.lower():
                return {"ok": True, "mode": "collocation", "feedback": f"✓ Great! Full collocation matched: '{clean_c}'!"}

        # Check near-miss spelling when typing a single word
        if " " not in guess and " " not in target and len(target) >= 5 and self._edit_distance_one(guess, target):
            return {
                "ok": False,
                "almost": True,
                "reason": f"Almost there! Check 1 letter spelling: {card.get('hint', target[0])}",
            }

        # Active Production: user wrote a multi-word sentence using the target word (or prefix stem >= 4 chars)
        words_in_guess = re.findall(r"[A-Za-z']+", guess)
        stem = target.lower()[: max(4, len(target) - 2)] if " " not in target else target.lower()
        uses_target = target.lower() in guess.lower() or any(w.lower().startswith(stem) for w in words_in_guess)
        if len(words_in_guess) >= 3 and uses_target:
            with self._lock:
                self._conn.execute(
                    "UPDATE vocab_cards SET last_user_sentence = ? WHERE id = ?",
                    (guess, int(card.get("card_id") or card.get("id"))),
                )
                self._conn.commit()
            if apple_suite is not None and getattr(apple_suite, "api_key", ""):
                prompt = (
                    f"Evaluate if the learner used the target English word/phrase '{target}' "
                    f"(meaning: {card.get('uzbek', '')}) naturally and grammatically in this sentence:\n"
                    f"\"{guess}\"\n"
                    "Reply ONLY JSON: {\"ok\": true/false, \"feedback_uz\": \"1 short Uzbek sentence\", \"better_en\": \"natural polish if needed or empty\"}."
                )
                ok_ai, payload = apple_suite._generate([{"text": prompt}], fast_mode=True)
                if ok_ai:
                    raw = "\n".join(p.get("text", "") for p in payload.get("parts", []) if p.get("text")).strip()
                    m = re.search(r"\{.*\}", raw, re.S)
                    if m:
                        try:
                            j = json.loads(m.group(0))
                            if j.get("ok", True):
                                polish = str(j.get("better_en") or "").strip()
                                msg = str(j.get("feedback_uz") or f"✓ Natural sentence with '{target}'!")
                                if polish:
                                    msg += f"  • Suggestion: {polish}"
                                return {"ok": True, "mode": "sentence", "feedback": msg}
                            return {
                                "ok": False,
                                "almost": True,
                                "reason": str(j.get("feedback_uz") or "That word doesn't quite fit this context — try again."),
                            }
                        except Exception:
                            pass
            return {"ok": True, "mode": "sentence", "feedback": f"✓ Great! Natural sentence written with '{target}'."}

        return {"ok": False, "almost": False, "reason": f"Hint: {card.get('hint', '')}"}

    def review_vocab_card(
        self,
        card_id: int,
        correct: bool,
        attempts: int = 1,
        now: float | None = None,
    ) -> dict[str, Any] | None:
        t = time.time() if now is None else now
        with self._lock:
            row = self._conn.execute("SELECT * FROM vocab_cards WHERE id = ?", (int(card_id),)).fetchone()
            if row is None:
                return None
            reps = int(row["repetitions"])
            interval = float(row["interval_sec"])
            ease = float(row["ease_factor"])
            lapses = int(row["lapses"])
            c_cnt = int(row["correct_count"])
            w_cnt = int(row["wrong_count"])

            clean_pass = correct and attempts <= 2
            if not clean_pass:
                reps = 0
                lapses += 1
                w_cnt += 1
                # Short 3-minute re-test so weak words stick right away
                interval = 180.0
                ease = max(1.3, ease - 0.20)
            else:
                c_cnt += 1
                if reps == 0:
                    interval = 3600.0 if attempts == 1 else 600.0
                elif reps == 1:
                    interval = 86400.0
                elif reps == 2:
                    interval = 3 * 86400.0
                else:
                    interval = max(86400.0, round(interval * ease))
                reps += 1
                ease = max(1.3, min(2.7, ease + (0.08 if attempts == 1 else -0.05)))

            next_due = t + interval
            self._conn.execute(
                """
                UPDATE vocab_cards
                SET repetitions = ?, interval_sec = ?, ease_factor = ?, next_due_at = ?,
                    lapses = ?, correct_count = ?, wrong_count = ?, last_reviewed_at = ?
                WHERE id = ?
                """,
                (reps, interval, ease, next_due, lapses, c_cnt, w_cnt, t, int(card_id)),
            )
            self._conn.commit()
        return {
            "card_id": int(card_id),
            "word": str(row["word"]),
            "repetitions": reps,
            "interval_sec": interval,
            "next_due_at": next_due,
        }

    def generate_ai_vocab_batch(self, apple_suite: Any, topic: str = "IELTS Academic", count: int = 8) -> dict[str, Any]:
        """Generate fresh IELTS Band 7.5-8.5 vocabulary cards tailored via Gemini."""
        existing = [c["word"] for c in self.list_vocab_cards(limit=80)]
        skip_str = ", ".join(existing[:50])
        prompt = (
            f"Generate {max(3, min(12, int(count)))} high-value IELTS Band 7.5-8.5 English words on topic '{topic}'. "
            f"Do NOT repeat these words: {skip_str}. "
            "Return ONLY a strict JSON array of objects, each with keys: "
            "\"word\" (single English word), \"pronunciation\" (General American US IPA + Uzbek phonetic reading, e.g. \"/teɪk/  •  teyk\"), "
            "\"uzbek\" (accurate concise Uzbek translation in Latin script), "
            "\"meaning_en\" (short English definition under 8 words), "
            "\"example\" (one crisp IELTS-level sentence containing that exact word)."
        )
        ok, payload = apple_suite._generate([{"text": prompt}], fast_mode=True)
        if not ok:
            return {"ok": False, "error": payload.get("error", "AI generation failed.")}
        raw_txt = "\n".join(p.get("text", "") for p in payload.get("parts", []) if p.get("text")).strip()
        m = re.search(r"\[.*\]", raw_txt, re.S)
        if not m:
            return {"ok": False, "error": "Invalid JSON returned by model."}
        try:
            items = json.loads(m.group(0))
        except Exception as exc:
            return {"ok": False, "error": f"JSON parse error: {exc}"}
        added = 0
        for it in items:
            if not isinstance(it, dict):
                continue
            w = str(it.get("word") or "").strip()
            uz = str(it.get("uzbek") or "").strip()
            pr = str(it.get("pronunciation") or "").strip()
            me = str(it.get("meaning_en") or "").strip()
            ex = str(it.get("example") or "").strip()
            if w and uz and " " not in w:
                res = self.add_vocab_card(w, uz, me, ex, topic=topic, pronunciation=pr)
                if res.get("ok"):
                    added += 1
        return {"ok": True, "added": added}
