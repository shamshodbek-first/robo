"""Persistent SQLite memory, FTS5 search, personal document RAG, and reminders."""

from __future__ import annotations

import hashlib
import math
import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable

_WORD_RE = re.compile(r"[\w']+", re.UNICODE)
_TEXT_EXTENSIONS = {".txt", ".md", ".csv", ".log"}


@dataclass
class Reminder:
    id: int
    message: str
    due_at: float
    created_at: float
    triggered: bool = False


class MemoryEngine:
    """Thread-safe SQLite storage for facts, conversations, local file RAG, and reminders."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._has_fts5 = False
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.executescript(
                """
                PRAGMA journal_mode=WAL;

                CREATE TABLE IF NOT EXISTS facts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    key TEXT UNIQUE NOT NULL,
                    value TEXT NOT NULL,
                    category TEXT DEFAULT 'general',
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS conversations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS doc_chunks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    file_path TEXT NOT NULL,
                    file_hash TEXT NOT NULL,
                    chunk_index INTEGER NOT NULL,
                    content TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_doc_path ON doc_chunks(file_path);

                CREATE TABLE IF NOT EXISTS reminders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    message TEXT NOT NULL,
                    due_at REAL NOT NULL,
                    created_at REAL NOT NULL,
                    triggered INTEGER DEFAULT 0
                );
                """
            )
            try:
                cur.execute(
                    "CREATE VIRTUAL TABLE IF NOT EXISTS conv_fts USING fts5(content, content='conversations', content_rowid='id');"
                )
                cur.execute(
                    "CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5(file_path, content, content='doc_chunks', content_rowid='id');"
                )
                self._has_fts5 = True
            except sqlite3.OperationalError:
                self._has_fts5 = False
            self._conn.commit()

    def purge_non_document_chunks(self) -> int:
        """Remove previously indexed code/desktop/temp chunks so RAG stays focused on personal documents."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, file_path FROM doc_chunks"
            ).fetchall()
            to_del = [
                r["id"]
                for r in rows
                if "/Projects/" in r["file_path"]
                or "/Desktop/" in r["file_path"]
                or Path(r["file_path"]).suffix.lower() not in _TEXT_EXTENSIONS
            ]
            if not to_del:
                return 0
            for cid in to_del:
                if self._has_fts5:
                    self._conn.execute("DELETE FROM docs_fts WHERE rowid = ?", (cid,))
                self._conn.execute("DELETE FROM doc_chunks WHERE id = ?", (cid,))
            self._conn.commit()
            return len(to_del)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ------------------------------------------------------------------
    # Long-term Personal Facts
    # ------------------------------------------------------------------
    def remember_fact(self, key: str, value: str, category: str = "general") -> None:
        now = time.time()
        clean_key = key.strip().lower().replace(" ", "_")
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO facts(key, value, category, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    category = excluded.category,
                    updated_at = excluded.updated_at
                """,
                (clean_key, value.strip(), category.strip(), now),
            )
            self._conn.commit()

    def list_facts(self, limit: int = 30) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT key, value, category, updated_at FROM facts ORDER BY updated_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def forget_fact(self, key: str) -> bool:
        clean_key = key.strip().lower().replace(" ", "_")
        with self._lock:
            cur = self._conn.execute("DELETE FROM facts WHERE key = ?", (clean_key,))
            self._conn.commit()
            return cur.rowcount > 0

    def format_facts_for_prompt(self, limit: int = 25) -> str:
        facts = self.list_facts(limit=limit)
        if not facts:
            return "No saved personal facts yet."
        return "\n".join(f"- [{f['category']}] {f['key']}: {f['value']}" for f in facts)

    # ------------------------------------------------------------------
    # Conversations & Search
    # ------------------------------------------------------------------
    def log_turn(self, role: str, content: str) -> int:
        text = content.strip()
        if not text:
            return -1
        now = time.time()
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO conversations(role, content, created_at) VALUES (?, ?, ?)",
                (role, text, now),
            )
            rowid = cur.lastrowid or 0
            if self._has_fts5 and rowid:
                self._conn.execute(
                    "INSERT INTO conv_fts(rowid, content) VALUES (?, ?)", (rowid, text)
                )
            self._conn.commit()
            return rowid

    def recent_conversations(self, limit: int = 12) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, role, content, created_at FROM conversations ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in reversed(rows)]

    # ------------------------------------------------------------------
    # Personal Documents RAG
    # ------------------------------------------------------------------
    @staticmethod
    def _chunk_text(text: str, chunk_size: int = 750, overlap: int = 120) -> list[str]:
        clean = text.strip()
        if not clean:
            return []
        if len(clean) <= chunk_size:
            return [clean]
        chunks: list[str] = []
        start = 0
        while start < len(clean):
            end = min(len(clean), start + chunk_size)
            chunks.append(clean[start:end])
            if end >= len(clean):
                break
            start = max(start + 1, end - overlap)
        return chunks

    def index_directory(self, directory: Path, max_files: int = 150, max_bytes: int = 200_000) -> dict:
        """Index readable text/code/markdown files in a directory for RAG."""
        target = Path(directory).expanduser()
        if not target.exists() or not target.is_dir():
            return {"indexed_files": 0, "skipped": 0, "error": f"Directory not found: {target}"}

        indexed_files = 0
        skipped = 0
        total_chunks = 0
        now = time.time()

        for file_path in target.rglob("*"):
            if indexed_files >= max_files:
                break
            if not file_path.is_file():
                continue
            if any(part.startswith(".") or part in {"node_modules", "__pycache__", "venv", ".venv"} for part in file_path.parts):
                continue
            if file_path.suffix.lower() not in _TEXT_EXTENSIONS:
                continue
            try:
                if file_path.stat().st_size > max_bytes:
                    skipped += 1
                    continue
                content = file_path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                skipped += 1
                continue

            file_hash = hashlib.sha256(content.encode("utf-8", errors="ignore")).hexdigest()[:16]
            str_path = str(file_path)

            with self._lock:
                existing = self._conn.execute(
                    "SELECT file_hash FROM doc_chunks WHERE file_path = ? LIMIT 1",
                    (str_path,),
                ).fetchone()
                if existing and existing["file_hash"] == file_hash:
                    skipped += 1
                    continue

                if self._has_fts5:
                    old_ids = self._conn.execute(
                        "SELECT id FROM doc_chunks WHERE file_path = ?", (str_path,)
                    ).fetchall()
                    for row in old_ids:
                        self._conn.execute("DELETE FROM docs_fts WHERE rowid = ?", (row["id"],))
                self._conn.execute("DELETE FROM doc_chunks WHERE file_path = ?", (str_path,))

                chunks = self._chunk_text(content)
                for idx, chunk in enumerate(chunks):
                    cur = self._conn.execute(
                        """
                        INSERT INTO doc_chunks(file_path, file_hash, chunk_index, content, updated_at)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (str_path, file_hash, idx, chunk, now),
                    )
                    if self._has_fts5 and cur.lastrowid:
                        self._conn.execute(
                            "INSERT INTO docs_fts(rowid, file_path, content) VALUES (?, ?, ?)",
                            (cur.lastrowid, str_path, chunk),
                        )
                    total_chunks += 1
                self._conn.commit()
                indexed_files += 1

        return {"indexed_files": indexed_files, "total_chunks": total_chunks, "skipped": skipped}

    def search_memory(self, query: str, limit: int = 6) -> dict:
        """Search across facts, conversation history, and indexed local documents."""
        tokens = [t.lower() for t in _WORD_RE.findall(query) if len(t) >= 2]
        if not tokens:
            return {"facts": [], "conversations": [], "documents": []}

        with self._lock:
            # 1. Facts match
            facts = [
                f
                for f in self.list_facts(limit=100)
                if any(t in f["key"].lower() or t in f["value"].lower() for t in tokens)
            ][:limit]

            # 2. Conversations match (FTS5 or LIKE fallback)
            convs: list[dict] = []
            if self._has_fts5:
                fts_query = " OR ".join(f'"{t}"' for t in tokens[:6])
                try:
                    rows = self._conn.execute(
                        """
                        SELECT c.role, c.content, c.created_at
                        FROM conv_fts f
                        JOIN conversations c ON c.id = f.rowid
                        WHERE conv_fts MATCH ?
                        ORDER BY rank LIMIT ?
                        """,
                        (fts_query, limit),
                    ).fetchall()
                    convs = [
                        {
                            "role": r["role"],
                            "content": r["content"],
                            "time": datetime.fromtimestamp(r["created_at"]).strftime("%Y-%m-%d %H:%M"),
                        }
                        for r in rows
                    ]
                except sqlite3.OperationalError:
                    convs = []

            if not convs:
                like_pattern = f"%{tokens[0]}%"
                rows = self._conn.execute(
                    "SELECT role, content, created_at FROM conversations WHERE lower(content) LIKE ? ORDER BY id DESC LIMIT ?",
                    (like_pattern, limit),
                ).fetchall()
                convs = [
                    {
                        "role": r["role"],
                        "content": r["content"],
                        "time": datetime.fromtimestamp(r["created_at"]).strftime("%Y-%m-%d %H:%M"),
                    }
                    for r in rows
                ]

            # 3. Document chunks ranked by token overlap
            docs: list[dict] = []
            if self._has_fts5:
                fts_query = " OR ".join(f'"{t}"' for t in tokens[:6])
                try:
                    rows = self._conn.execute(
                        """
                        SELECT d.file_path, d.chunk_index, d.content
                        FROM docs_fts f
                        JOIN doc_chunks d ON d.id = f.rowid
                        WHERE docs_fts MATCH ?
                        ORDER BY rank LIMIT ?
                        """,
                        (fts_query, limit),
                    ).fetchall()
                    docs = [dict(r) for r in rows]
                except sqlite3.OperationalError:
                    docs = []

            if not docs:
                rows = self._conn.execute(
                    "SELECT file_path, chunk_index, content FROM doc_chunks LIMIT 500"
                ).fetchall()
                scored: list[tuple[float, dict]] = []
                for r in rows:
                    low = (r["file_path"] + " " + r["content"]).lower()
                    hits = sum(1 for t in tokens if t in low)
                    if hits > 0:
                        score = hits / math.sqrt(len(tokens))
                        scored.append((score, dict(r)))
                scored.sort(key=lambda x: x[0], reverse=True)
                docs = [item[1] for item in scored[:limit]]

        return {"facts": facts, "conversations": convs, "documents": docs}

    # ------------------------------------------------------------------
    # Reminders & Timers
    # ------------------------------------------------------------------
    @staticmethod
    def parse_due_timestamp(delay_seconds: float | None = None, due_at_iso: str | None = None) -> float:
        now = time.time()
        raw = (due_at_iso or "").strip()
        if raw:
            rel_m = re.fullmatch(r"\+?\s*(\d+(?:\.\d+)?)\s*(s|sec|secs|m|min|mins|h|hr|hrs|d|day|days)", raw.lower())
            if rel_m:
                val = float(rel_m.group(1))
                unit = rel_m.group(2)[0]
                mult = {"s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}.get(unit, 60.0)
                return now + max(1.0, val * mult)

            time_m = re.fullmatch(r"(\d{1,2}):(\d{2})(?::(\d{2}))?", raw)
            if time_m:
                hh, mm, ss = int(time_m.group(1)), int(time_m.group(2)), int(time_m.group(3) or 0)
                if 0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59:
                    local_now = datetime.now()
                    cand = local_now.replace(hour=hh, minute=mm, second=ss, microsecond=0)
                    if cand.timestamp() <= now:
                        cand += timedelta(days=1)
                    return cand.timestamp()

            iso_norm = raw.replace("Z", "+00:00") if raw.endswith("Z") else raw
            try:
                dt = datetime.fromisoformat(iso_norm)
                if dt.tzinfo is not None:
                    return dt.astimezone().timestamp()
                return dt.timestamp()
            except ValueError:
                pass

        if delay_seconds is not None:
            return now + max(0.0, float(delay_seconds))
        return now + 60.0

    def add_reminder(self, message: str, delay_seconds: float | None = None, due_at_iso: str | None = None) -> Reminder:
        now = time.time()
        due_at = self.parse_due_timestamp(delay_seconds=delay_seconds, due_at_iso=due_at_iso)
        clean_msg = (message or "").strip() or "Reminder"

        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO reminders(message, due_at, created_at, triggered) VALUES (?, ?, ?, 0)",
                (clean_msg, due_at, now),
            )
            self._conn.commit()
            return Reminder(
                id=cur.lastrowid or 0,
                message=clean_msg,
                due_at=due_at,
                created_at=now,
                triggered=False,
            )

    def _row_to_reminder_dict(self, r: sqlite3.Row, now: float | None = None) -> dict:
        t = now if now is not None else time.time()
        due_ts = float(r["due_at"])
        return {
            "id": int(r["id"]),
            "message": r["message"],
            "due_at": datetime.fromtimestamp(due_ts).strftime("%Y-%m-%d %H:%M:%S"),
            "due_short": datetime.fromtimestamp(due_ts).strftime("%H:%M"),
            "due_ts": due_ts,
            "remaining_seconds": round(due_ts - t, 1),
            "overdue": (due_ts <= t) and not bool(r["triggered"]),
            "triggered": bool(r["triggered"]),
        }

    def list_reminders(self, include_triggered: bool = False) -> list[dict]:
        now = time.time()
        with self._lock:
            query = "SELECT id, message, due_at, created_at, triggered FROM reminders"
            if not include_triggered:
                query += " WHERE triggered = 0"
            query += " ORDER BY due_at ASC"
            rows = self._conn.execute(query).fetchall()
            return [self._row_to_reminder_dict(r, now=now) for r in rows]

    def _resolve_reminder_rows(
        self,
        reminder_id: int | None = None,
        query: str = "",
        include_triggered: bool = False,
    ) -> list[sqlite3.Row]:
        where = "" if include_triggered else "WHERE triggered = 0 "
        rows = self._conn.execute(
            f"SELECT id, message, due_at, created_at, triggered FROM reminders {where}ORDER BY triggered ASC, due_at ASC"
        ).fetchall()
        if not rows:
            return []
        if reminder_id is not None and int(reminder_id) > 0:
            return [r for r in rows if int(r["id"]) == int(reminder_id)]
        q = (query or "").strip().lower()
        if q in {"all", "hammasi", "barchasi", "*"}:
            return list(rows)
        if q:
            exact = [r for r in rows if str(r["message"]).strip().lower() == q]
            if exact:
                return exact[:1]
            sub = [r for r in rows if q in str(r["message"]).strip().lower()]
            if sub:
                return sub[:1]
            return []
        return [rows[0]] if len(rows) == 1 else []

    def delete_reminder(self, reminder_id: int | None = None, query: str = "") -> list[dict]:
        with self._lock:
            targets = self._resolve_reminder_rows(reminder_id=reminder_id, query=query, include_triggered=True)
            if not targets:
                return []
            deleted = [self._row_to_reminder_dict(r) for r in targets]
            ids = [int(r["id"]) for r in targets]
            placeholders = ",".join("?" for _ in ids)
            self._conn.execute(f"DELETE FROM reminders WHERE id IN ({placeholders})", ids)
            self._conn.commit()
            return deleted

    def complete_reminder(self, reminder_id: int | None = None, query: str = "") -> dict | None:
        with self._lock:
            targets = self._resolve_reminder_rows(reminder_id=reminder_id, query=query, include_triggered=False)
            if not targets:
                return None
            row = targets[0]
            self._conn.execute("UPDATE reminders SET triggered = 1 WHERE id = ?", (int(row["id"]),))
            self._conn.commit()
            updated = self._conn.execute(
                "SELECT id, message, due_at, created_at, triggered FROM reminders WHERE id = ?",
                (int(row["id"]),),
            ).fetchone()
            return self._row_to_reminder_dict(updated) if updated else None

    def snooze_reminder(
        self,
        reminder_id: int | None = None,
        query: str = "",
        delay_seconds: float | None = 600.0,
        due_at_iso: str | None = None,
        new_message: str | None = None,
    ) -> dict | None:
        with self._lock:
            targets = self._resolve_reminder_rows(reminder_id=reminder_id, query=query, include_triggered=True)
            if not targets:
                return None
            row = targets[0]
            rid = int(row["id"])
            new_due = self.parse_due_timestamp(
                delay_seconds=delay_seconds if due_at_iso is None else None,
                due_at_iso=due_at_iso,
            )
            clean_msg = (new_message or "").strip() or str(row["message"])
            self._conn.execute(
                "UPDATE reminders SET due_at = ?, message = ?, triggered = 0 WHERE id = ?",
                (new_due, clean_msg, rid),
            )
            self._conn.commit()
            updated = self._conn.execute(
                "SELECT id, message, due_at, created_at, triggered FROM reminders WHERE id = ?",
                (rid,),
            ).fetchone()
            return self._row_to_reminder_dict(updated) if updated else None

    def pop_due_reminders(self) -> list[Reminder]:
        now = time.time()
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, message, due_at, created_at FROM reminders WHERE triggered = 0 AND due_at <= ?",
                (now,),
            ).fetchall()
            if not rows:
                return []
            ids = [r["id"] for r in rows]
            placeholders = ",".join("?" for _ in ids)
            self._conn.execute(
                f"UPDATE reminders SET triggered = 1 WHERE id IN ({placeholders})",
                ids,
            )
            self._conn.commit()
            return [
                Reminder(
                    id=r["id"],
                    message=r["message"],
                    due_at=r["due_at"],
                    created_at=r["created_at"],
                    triggered=True,
                )
                for r in rows
            ]
