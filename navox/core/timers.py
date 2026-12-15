"""Live countdown Timer manager with background completion alerts and UI events."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable


@dataclass
class ActiveTimer:
    id: int
    label: str
    duration_seconds: float
    started_at: float
    ends_at: float
    paused: bool = False
    remaining_when_paused: float = 0.0

    def remaining_seconds(self, now: float | None = None) -> float:
        if self.paused:
            return max(0.0, self.remaining_when_paused)
        t = now if now is not None else time.monotonic()
        return max(0.0, self.ends_at - t)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "label": self.label,
            "duration_seconds": self.duration_seconds,
            "remaining_seconds": round(self.remaining_seconds(), 1),
            "paused": self.paused,
        }


class TimerManager:
    """Manages active countdown timers and notifies UI & voice agent when finished."""

    def __init__(
        self,
        on_timer_changed: Callable[[list[dict]], None] | None = None,
        on_timer_finished: Callable[[dict], None] | None = None,
    ) -> None:
        self.on_timer_changed = on_timer_changed
        self.on_timer_finished = on_timer_finished
        self._lock = threading.RLock()
        self._timers: dict[int, ActiveTimer] = {}
        self._next_id = 1
        self._running = False
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True, name="navox-timers")
        self._thread.start()

    def stop(self) -> None:
        self._running = False

    def create_timer(self, duration_seconds: float, label: str = "Timer") -> dict:
        dur = max(0.05, float(duration_seconds))
        now = time.monotonic()
        with self._lock:
            tid = self._next_id
            self._next_id += 1
            item = ActiveTimer(
                id=tid,
                label=label.strip() or "Timer",
                duration_seconds=dur,
                started_at=now,
                ends_at=now + dur,
            )
            self._timers[tid] = item
            snapshot = [t.to_dict() for t in self._timers.values()]
        if self.on_timer_changed:
            self.on_timer_changed(snapshot)
        return item.to_dict()

    def cancel_timer(self, timer_id: int) -> bool:
        with self._lock:
            removed = self._timers.pop(int(timer_id), None)
            snapshot = [t.to_dict() for t in self._timers.values()]
        if removed is not None and self.on_timer_changed:
            self.on_timer_changed(snapshot)
        return removed is not None

    def cancel_matching(self, timer_id: int | None = None, label_query: str = "") -> list[dict]:
        with self._lock:
            removed: list[dict] = []
            if timer_id is not None and int(timer_id) > 0:
                item = self._timers.pop(int(timer_id), None)
                if item is not None:
                    removed.append(item.to_dict())
            else:
                q = (label_query or "").strip().lower()
                if q in {"all", "hammasi", "barchasi"}:
                    removed = [t.to_dict() for t in self._timers.values()]
                    self._timers.clear()
                elif q:
                    hit = next((t for t in self._timers.values() if q in t.label.lower()), None)
                    if hit is not None:
                        removed.append(self._timers.pop(hit.id).to_dict())
                elif len(self._timers) == 1:
                    only_id = next(iter(self._timers))
                    removed.append(self._timers.pop(only_id).to_dict())
            snapshot = [t.to_dict() for t in self._timers.values()]
        if removed and self.on_timer_changed:
            self.on_timer_changed(snapshot)
        return removed

    def adjust_timer(self, timer_id: int, delta_seconds: float) -> dict | None:
        now = time.monotonic()
        with self._lock:
            t = self._timers.get(int(timer_id))
            if t is None:
                return None
            if t.paused:
                t.remaining_when_paused = max(1.0, t.remaining_when_paused + float(delta_seconds))
            else:
                rem = max(1.0, t.remaining_seconds(now) + float(delta_seconds))
                t.ends_at = now + rem
            t.duration_seconds = max(t.duration_seconds, t.remaining_seconds(now))
            res = t.to_dict()
            snapshot = [item.to_dict() for item in self._timers.values()]
        if self.on_timer_changed:
            self.on_timer_changed(snapshot)
        return res

    def toggle_pause(self, timer_id: int) -> dict | None:
        now = time.monotonic()
        with self._lock:
            t = self._timers.get(int(timer_id))
            if t is None:
                return None
            if t.paused:
                t.ends_at = now + t.remaining_when_paused
                t.paused = False
            else:
                t.remaining_when_paused = t.remaining_seconds(now)
                t.paused = True
            res = t.to_dict()
            snapshot = [item.to_dict() for item in self._timers.values()]
        if self.on_timer_changed:
            self.on_timer_changed(snapshot)
        return res

    def list_timers(self) -> list[dict]:
        with self._lock:
            return [t.to_dict() for t in self._timers.values()]

    def has_active_timers(self) -> bool:
        with self._lock:
            return bool(self._timers)

    def _loop(self) -> None:
        while self._running:
            time.sleep(0.5)
            now = time.monotonic()
            finished: list[dict] = []
            snapshot: list[dict] | None = None
            with self._lock:
                done_ids = [
                    tid for tid, t in self._timers.items()
                    if not t.paused and t.ends_at <= now
                ]
                for tid in done_ids:
                    item = self._timers.pop(tid)
                    finished.append(item.to_dict())
                if done_ids:
                    snapshot = [t.to_dict() for t in self._timers.values()]

            if snapshot is not None and self.on_timer_changed:
                self.on_timer_changed(snapshot)
            for fin in finished:
                if self.on_timer_finished:
                    self.on_timer_finished(fin)
