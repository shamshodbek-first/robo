"""Instant 0ms Spotlight Engine: math, CBU/FX currency converter, units, world clock, apps, files, and commands."""

from __future__ import annotations

import ast
from datetime import datetime
import json
import math
import operator
import os
from pathlib import Path
import re
import threading
import time
from typing import Any
from zoneinfo import ZoneInfo

import requests

from navox.config import DATA_DIR
from navox.core.app_intents import AppIntentsEngine
from navox.core.memory import MemoryEngine
from navox.core.system_profiler import SystemProfiler, resolve_app_icon_path

_CACHE_FILE = DATA_DIR / "currency_rates.json"
_CACHE_TTL_SEC = 6 * 3600

# Offline resilient baseline (1 USD = X currency); refreshed in background from CBU Uzbekistan & open.er-api
_FALLBACK_USD_RATES: dict[str, float] = {
    "USD": 1.0,
    "UZS": 12850.0,
    "EUR": 0.94,
    "RUB": 98.0,
    "GBP": 0.79,
    "TRY": 34.5,
    "KZT": 495.0,
    "CNY": 7.24,
    "AED": 3.6725,
    "KRW": 1395.0,
    "JPY": 152.0,
    "SAR": 3.75,
    "KGS": 86.5,
    "TJS": 10.65,
}

_CURRENCY_ALIASES: dict[str, str] = {
    "$": "USD",
    "usd": "USD",
    "dollar": "USD",
    "dollars": "USD",
    "dollor": "USD",
    "baks": "USD",
    "uzs": "UZS",
    "som": "UZS",
    "so'm": "UZS",
    "sum": "UZS",
    "soum": "UZS",
    "сўм": "UZS",
    "€": "EUR",
    "eur": "EUR",
    "euro": "EUR",
    "yevro": "EUR",
    "evro": "EUR",
    "₽": "RUB",
    "rub": "RUB",
    "rubl": "RUB",
    "ruble": "RUB",
    "£": "GBP",
    "gbp": "GBP",
    "pound": "GBP",
    "funt": "GBP",
    "try": "TRY",
    "lira": "TRY",
    "kzt": "KZT",
    "tenge": "KZT",
    "cny": "CNY",
    "yuan": "CNY",
    "aed": "AED",
    "dirham": "AED",
    "krw": "KRW",
    "won": "KRW",
    "¥": "JPY",
    "jpy": "JPY",
    "yen": "JPY",
    "sar": "SAR",
    "kgs": "KGS",
    "tjs": "TJS",
}

_CITY_TIMEZONES: dict[str, tuple[str, str]] = {
    "tashkent": ("Asia/Tashkent", "Tashkent"),
    "toshkent": ("Asia/Tashkent", "Toshkent"),
    "samarkand": ("Asia/Samarkand", "Samarkand"),
    "samarqand": ("Asia/Samarkand", "Samarqand"),
    "bukhara": ("Asia/Samarkand", "Bukhara"),
    "buxoro": ("Asia/Samarkand", "Buxoro"),
    "london": ("Europe/London", "London"),
    "new york": ("America/New_York", "New York"),
    "nyc": ("America/New_York", "New York"),
    "tokyo": ("Asia/Tokyo", "Tokyo"),
    "tokio": ("Asia/Tokyo", "Tokyo"),
    "moscow": ("Europe/Moscow", "Moscow"),
    "moskva": ("Europe/Moscow", "Moskva"),
    "dubai": ("Asia/Dubai", "Dubai"),
    "dubay": ("Asia/Dubai", "Dubay"),
    "istanbul": ("Europe/Istanbul", "Istanbul"),
    "seoul": ("Asia/Seoul", "Seoul"),
    "seul": ("Asia/Seoul", "Seul"),
    "berlin": ("Europe/Berlin", "Berlin"),
    "paris": ("Europe/Paris", "Paris"),
    "parij": ("Europe/Paris", "Parij"),
    "beijing": ("Asia/Shanghai", "Beijing"),
    "pekin": ("Asia/Shanghai", "Pekin"),
    "almaty": ("Asia/Almaty", "Almaty"),
    "astana": ("Asia/Almaty", "Astana"),
    "bishkek": ("Asia/Bishkek", "Bishkek"),
    "dushanbe": ("Asia/Dushanbe", "Dushanbe"),
    "san francisco": ("America/Los_Angeles", "San Francisco"),
    "los angeles": ("America/Los_Angeles", "Los Angeles"),
    "singapore": ("Asia/Singapore", "Singapore"),
    "utc": ("UTC", "UTC"),
}

_UNIT_FACTORS: dict[str, tuple[str, float]] = {
    # length -> meter
    "km": ("length", 1000.0),
    "m": ("length", 1.0),
    "cm": ("length", 0.01),
    "mm": ("length", 0.001),
    "mi": ("length", 1609.344),
    "mile": ("length", 1609.344),
    "miles": ("length", 1609.344),
    "ft": ("length", 0.3048),
    "inch": ("length", 0.0254),
    "in": ("length", 0.0254),
    # weight -> gram
    "kg": ("weight", 1000.0),
    "g": ("weight", 1.0),
    "mg": ("weight", 0.001),
    "lb": ("weight", 453.59237),
    "lbs": ("weight", 453.59237),
    "oz": ("weight", 28.34952),
    # data -> byte
    "tb": ("data", 1024.0 ** 4),
    "gb": ("data", 1024.0 ** 3),
    "mb": ("data", 1024.0 ** 2),
    "kb": ("data", 1024.0),
    # time -> second
    "d": ("time", 86400.0),
    "day": ("time", 86400.0),
    "days": ("time", 86400.0),
    "kun": ("time", 86400.0),
    "h": ("time", 3600.0),
    "hr": ("time", 3600.0),
    "hour": ("time", 3600.0),
    "hours": ("time", 3600.0),
    "soat": ("time", 3600.0),
    "min": ("time", 60.0),
    "mins": ("time", 60.0),
    "minut": ("time", 60.0),
    "daqiqa": ("time", 60.0),
    "s": ("time", 1.0),
    "sec": ("time", 1.0),
    "soniya": ("time", 1.0),
}

_SAFE_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_SAFE_UNARY_OPS = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_SAFE_FUNCS = {
    "sqrt": math.sqrt,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "log": math.log,
    "log10": math.log10,
    "abs": abs,
    "round": round,
    "pow": pow,
}
_SAFE_CONSTS = {"pi": math.pi, "e": math.e}

_PCT_OF_RE = re.compile(r"^\s*([-+]?\d+(?:[.,]\d+)?)\s*%\s*(?:of|dan|ning)\s+([-+]?\d+(?:[.,]\d+)?)\s*$", re.I)
_CURR_RE = re.compile(
    r"^\s*([$€₽£¥]?)\s*([-+]?\d[\d\s,_]*(?:[.,]\d+)?)\s*([a-zA-Zа-яА-ЯёЁўқғҳ'$€₽£¥]{1,12})?\s*"
    r"(?:to|in|into|->|=>|=|ga|dan|necha|qancha)?\s*([a-zA-Zа-яА-ЯёЁўқғҳ'$€₽£¥]{1,12})?\s*$",
    re.I,
)
_UNIT_RE = re.compile(
    r"^\s*([-+]?\d+(?:[.,]\d+)?)\s*([a-zA-Z°]+)\s+(?:to|in|->|=|ga)\s+([a-zA-Z°]+)\s*$",
    re.I,
)


def _format_num(val: float, decimals: int = 2) -> str:
    if math.isnan(val) or math.isinf(val):
        return str(val)
    if abs(val - round(val)) < 1e-7 and abs(val) < 1e15:
        return f"{int(round(val)):,}".replace(",", " ")
    if abs(val) >= 1000:
        return f"{val:,.{decimals}f}".replace(",", " ").rstrip("0").rstrip(".")
    out = f"{val:.6f}".rstrip("0").rstrip(".")
    return out or "0"


def _eval_ast(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _eval_ast(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return float(node.value)
    if isinstance(node, ast.Name):
        key = node.id.lower()
        if key in _SAFE_CONSTS:
            return _SAFE_CONSTS[key]
        raise ValueError(f"Unknown symbol: {node.id}")
    if isinstance(node, ast.UnaryOp) and type(node.op) in _SAFE_UNARY_OPS:
        return float(_SAFE_UNARY_OPS[type(node.op)](_eval_ast(node.operand)))
    if isinstance(node, ast.BinOp) and type(node.op) in _SAFE_BIN_OPS:
        right = _eval_ast(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 1000:
            raise ValueError("Exponent too large")
        return float(_SAFE_BIN_OPS[type(node.op)](_eval_ast(node.left), right))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        fn = _SAFE_FUNCS.get(node.func.id.lower())
        if fn is None or node.keywords:
            raise ValueError("Unsupported function")
        args = [_eval_ast(a) for a in node.args]
        return float(fn(*args))
    raise ValueError("Unsupported expression")


def evaluate_math(query: str) -> dict[str, Any] | None:
    """Safely evaluate arithmetic, percentages, and scientific expressions."""
    q = query.strip()
    if not q:
        return None
    m_pct = _PCT_OF_RE.match(q)
    if m_pct:
        pct = float(m_pct.group(1).replace(",", "."))
        base = float(m_pct.group(2).replace(",", "."))
        val = base * (pct / 100.0)
        return {"ok": True, "expression": q, "value": val, "formatted": _format_num(val)}

    if not re.search(r"[+\-*/%^()]", q) and not any(fn in q.lower() for fn in ("sqrt(", "sin(", "cos(", "log(")):
        return None

    expr = q.lstrip("=").strip().replace("×", "*").replace("÷", "/").replace("^", "**")
    expr = re.sub(r"(\d+(?:\.\d+)?)k\b", r"(\1*1000)", expr, flags=re.I)
    expr = re.sub(r"(\d+(?:\.\d+)?)m\b", r"(\1*1000000)", expr, flags=re.I)
    try:
        tree = ast.parse(expr, mode="eval")
        val = _eval_ast(tree)
        return {"ok": True, "expression": q, "value": val, "formatted": _format_num(val)}
    except Exception:
        return None


class CurrencyRateStore:
    """Thread-safe currency rate store backed by CBU Uzbekistan + open.er-api with disk cache."""

    def __init__(self, cache_path: Path | None = None) -> None:
        self.cache_path = cache_path or _CACHE_FILE
        self._lock = threading.Lock()
        self._rates: dict[str, float] = dict(_FALLBACK_USD_RATES)
        self._updated_at: float = 0.0
        self._source: str = "cached baseline"
        self._refreshing = False
        self._load_disk_cache()

    def _load_disk_cache(self) -> None:
        if not self.cache_path.exists():
            return
        try:
            raw = json.loads(self.cache_path.read_text(encoding="utf-8"))
            rates = raw.get("rates")
            if isinstance(rates, dict) and rates.get("UZS"):
                self._rates.update({str(k).upper(): float(v) for k, v in rates.items() if float(v) > 0})
                self._updated_at = float(raw.get("updated_at", 0.0))
                self._source = str(raw.get("source", "CBU cached"))
        except Exception:
            pass

    def _save_disk_cache(self) -> None:
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            self.cache_path.write_text(
                json.dumps({"updated_at": self._updated_at, "source": self._source, "rates": self._rates}),
                encoding="utf-8",
            )
        except Exception:
            pass

    def ensure_fresh_async(self) -> None:
        with self._lock:
            stale = (time.time() - self._updated_at) > _CACHE_TTL_SEC
            if not stale or self._refreshing:
                return
            self._refreshing = True
        threading.Thread(target=self._refresh_sync, daemon=True, name="navox-fx-refresh").start()

    def refresh_sync(self) -> bool:
        return self._refresh_sync()

    def _refresh_sync(self) -> bool:
        ok = False
        new_rates = dict(self._rates)
        src_parts: list[str] = []
        try:
            resp = requests.get("https://open.er-api.com/v6/latest/USD", timeout=4.5)
            if resp.ok:
                data = resp.json()
                r = data.get("rates") or {}
                for k, v in r.items():
                    if isinstance(v, (int, float)) and v > 0:
                        new_rates[str(k).upper()] = float(v)
                src_parts.append("FX")
                ok = True
        except Exception:
            pass
        try:
            cbu = requests.get("https://cbu.uz/uz/arkhiv-kursov-valyut/json/", timeout=4.5)
            if cbu.ok:
                rows = cbu.json()
                by_ccy = {str(x.get("Ccy", "")).upper(): x for x in rows if isinstance(x, dict)}
                usd_uzs = float((by_ccy.get("USD") or {}).get("Rate", 0) or 0)
                if usd_uzs > 1000:
                    new_rates["UZS"] = usd_uzs
                    for ccy in ("EUR", "RUB", "GBP", "KZT", "TRY", "CNY", "JPY", "KRW", "AED"):
                        rate_uzs = float((by_ccy.get(ccy) or {}).get("Rate", 0) or 0)
                        nominal = float((by_ccy.get(ccy) or {}).get("Nominal", 1) or 1)
                        if rate_uzs > 0 and nominal > 0:
                            new_rates[ccy] = usd_uzs / (rate_uzs / nominal)
                    src_parts.insert(0, "CBU.uz")
                    ok = True
        except Exception:
            pass

        with self._lock:
            self._refreshing = False
            if ok:
                self._rates = new_rates
                self._updated_at = time.time()
                self._source = " + ".join(src_parts) or "Live"
                self._save_disk_cache()
        return ok

    def convert(self, amount: float, src: str, dst: str, fetch_if_stale: bool = False) -> dict[str, Any]:
        s = _normalize_currency(src)
        d = _normalize_currency(dst)
        if not s or not d:
            return {"ok": False, "error": f"Unknown currency: {src} -> {dst}"}
        if fetch_if_stale and (time.time() - self._updated_at) > _CACHE_TTL_SEC:
            self._refresh_sync()
        else:
            self.ensure_fresh_async()

        with self._lock:
            r_src = self._rates.get(s)
            r_dst = self._rates.get(d)
            source = self._source
        if not r_src or not r_dst:
            return {"ok": False, "error": f"Rate unavailable for {s}->{d}"}

        result = float(amount) * (r_dst / r_src)
        unit_rate = r_dst / r_src
        decimals = 0 if d == "UZS" and result >= 100 else 2
        return {
            "ok": True,
            "amount": float(amount),
            "from_currency": s,
            "to_currency": d,
            "result": result,
            "formatted": f"{_format_num(result, decimals)} {d}",
            "rate_text": f"1 {s} = {_format_num(unit_rate, 2 if d != 'UZS' else 0)} {d}",
            "source": source,
        }


_DEFAULT_FX = CurrencyRateStore()


def _normalize_currency(token: str | None) -> str | None:
    if not token:
        return None
    t = token.strip().lower().rstrip("?.!,")
    if t in _CURRENCY_ALIASES:
        return _CURRENCY_ALIASES[t]
    up = t.upper()
    if up in _FALLBACK_USD_RATES:
        return up
    return None


def parse_currency_query(query: str, store: CurrencyRateStore | None = None) -> dict[str, Any] | None:
    """Parse natural currency conversions like '100 USD to UZS', '100$ uzs', '50 evro so'm'."""
    m = _CURR_RE.match(query.strip())
    if not m:
        return None
    prefix_sym, num_raw, tok1, tok2 = m.groups()
    try:
        amount = float(num_raw.replace(" ", "").replace("_", "").replace(",", "."))
    except ValueError:
        return None

    c1 = _normalize_currency(prefix_sym) or _normalize_currency(tok1)
    c2 = _normalize_currency(tok2)
    if not c1:
        return None
    if not c2:
        c2 = "USD" if c1 == "UZS" else "UZS"
    if c1 == c2:
        return None
    fx = store or _DEFAULT_FX
    return fx.convert(amount, c1, c2, fetch_if_stale=False)


def parse_unit_query(query: str) -> dict[str, Any] | None:
    """Convert common length, weight, data, time, and temperature units."""
    m = _UNIT_RE.match(query.strip())
    if not m:
        return None
    val_raw, u1_raw, u2_raw = m.groups()
    try:
        val = float(val_raw.replace(",", "."))
    except ValueError:
        return None

    u1 = u1_raw.lower().replace("°", "")
    u2 = u2_raw.lower().replace("°", "")
    if u1 in {"c", "f", "k"} and u2 in {"c", "f", "k"} and u1 != u2:
        c = val if u1 == "c" else ((val - 32.0) * 5.0 / 9.0 if u1 == "f" else val - 273.15)
        out = c if u2 == "c" else (c * 9.0 / 5.0 + 32.0 if u2 == "f" else c + 273.15)
        return {
            "ok": True,
            "input": f"{_format_num(val)} °{u1.upper()}",
            "output": f"{_format_num(out)} °{u2.upper()}",
            "category": "Temperature",
        }

    f1 = _UNIT_FACTORS.get(u1)
    f2 = _UNIT_FACTORS.get(u2)
    if not f1 or not f2 or f1[0] != f2[0] or u1 == u2:
        return None
    out = val * f1[1] / f2[1]
    return {
        "ok": True,
        "input": f"{_format_num(val)} {u1}",
        "output": f"{_format_num(out)} {u2}",
        "category": f1[0].capitalize(),
    }


def resolve_time_query(city_or_timezone: str = "") -> dict[str, Any]:
    """Return local or world city time formatted for both spoken replies and Spotlight clock cards."""
    q = (city_or_timezone or "").strip()
    tz_info = None
    city_label = ""
    if q:
        low = q.lower()
        for key, (iana, label) in _CITY_TIMEZONES.items():
            if key in low:
                tz_info = ZoneInfo(iana)
                city_label = label
                break
        if tz_info is None:
            try:
                tz_info = ZoneInfo(q)
                city_label = q.split("/")[-1].replace("_", " ")
            except Exception:
                tz_info = None

    now = datetime.now(tz_info) if tz_info is not None else datetime.now().astimezone()
    tz_name = str(now.tzinfo) if tz_info is not None else (now.tzname() or "Local")
    if not city_label:
        city_label = tz_name.split("/")[-1].replace("_", " ")
    offset = now.strftime("%z")
    utc_str = f"UTC{offset[:3]}:{offset[3:]}" if len(offset) == 5 else "Local"

    return {
        "ok": True,
        "city": city_label,
        "timezone": tz_name,
        "utc_offset": utc_str,
        "time_hm": now.strftime("%H:%M"),
        "seconds": now.strftime("%S"),
        "date_str": now.strftime("%d %b %Y"),
        "weekday": now.strftime("%A"),
        "iso": now.isoformat(timespec="seconds"),
        "readable": now.strftime("%Y-%m-%d %H:%M:%S (%A)"),
    }


class SpotlightEngine:
    """Ranks instant calculator, FX, clock, system commands, apps, files, and AI fallback items."""

    _QUICK_ACTIONS: tuple[dict[str, str], ...] = (
        {"keys": "writing rewrite proofread summarize translate edit grammar", "title": "Writing Tools", "sub": "Proofread, rewrite tone, summarize or translate selection (Alt+W)", "action": "writing_tools_open", "badge": "Writing"},
        {"keys": "notifications alerts unread messages digest summary bildirishnoma", "title": "Priority Notifications", "sub": "AI summary of recent desktop notifications", "action": "notifications", "badge": "Digest"},
        {"keys": "spotify music playing song track media mpris audio", "title": "Now Playing (Media / Spotify)", "sub": "Show current MPRIS track, artist & player status", "action": "now_playing", "badge": "Media"},
        {"keys": "bluetooth bt speaker headphones buds device", "title": "Bluetooth Devices", "sub": "View paired devices & connection status", "action": "bt_status", "badge": "Bluetooth"},
        {"keys": "wifi wi-fi wireless network internet ssid", "title": "Wi-Fi Networks", "sub": "Inspect Wi-Fi status & available networks", "action": "wifi_status", "badge": "Wi-Fi"},
        {"keys": "dnd do not disturb mute notifications silence", "title": "Enable Do Not Disturb", "sub": "Silence KDE Plasma desktop notifications", "action": "dnd_on", "badge": "System"},
        {"keys": "dnd unmute notifications enable allow", "title": "Disable Do Not Disturb", "sub": "Restore KDE Plasma notifications", "action": "dnd_off", "badge": "System"},
        {"keys": "clock time date world tashkent london", "title": "Live Clock Widget", "sub": "Pin digital clock & date card", "action": "clock_card", "badge": "Clock"},
        {"keys": "control settings preferences voice mic model", "title": "Navox Control Center", "sub": "Configure voice, wake word & AI model", "action": "open_control", "badge": "Preferences"},
        {"keys": "clear dismiss close reset results", "title": "Clear Results", "sub": "Dismiss open Spotlight cards", "action": "clear_results", "badge": "HUD"},
        {"keys": "aura glow edge border monitor light siri", "title": "Toggle Screen Edge Aura", "sub": "Turn Apple Intelligence screen border glow ON or OFF", "action": "toggle_aura", "badge": "Display"},
        {"keys": "git repo commit branch status code", "title": "Git Projects Status", "sub": "Inspect branch & dirty state across ~/Projects", "action": "git_status", "badge": "Git", "dev_only": "1"},
        {"keys": "docker containers ps start stop", "title": "Docker Containers", "sub": "View running & stopped containers", "action": "docker_status", "badge": "Docker", "dev_only": "1"},
        {"keys": "power saver battery eco performance balanced profile", "title": "Power Profile: Power Saver", "sub": "Switch KDE power profile to Power Saver", "action": "power_profile", "badge": "Power"},
        {"keys": "night light warm filter display eye blue", "title": "Night Light ON / OFF", "sub": "Toggle KDE KWin Night Light warm filter", "action": "night_toggle", "badge": "Display"},
        {"keys": "notes note eslatma markdown list", "title": "Quick Notes", "sub": "View saved notes in ~/Documents/Notes", "action": "open_notes", "badge": "Notes"},
        {"keys": "agenda calendar reminders schedule today", "title": "Agenda & Reminders", "sub": "Show upcoming reminders & live timers", "action": "agenda_card", "badge": "Agenda"},
        {"keys": "calendar kalendar focus discipline schedule reja habit streak", "title": "Focus & Smart Calendar", "sub": "Daily focus discipline blocks, tomorrow plan & streaks", "action": "open_focus_calendar", "badge": "Calendar"},
        {"keys": "pomodoro timer taymer countdown clock 25", "title": "Pomodoro Floating Timer", "sub": "Show floating top-right Pomodoro widget on screen", "action": "show_pomodoro", "badge": "Pomodoro"},
        {"keys": "typing typingclub klaviatura 15", "title": "Focus: TypingClub (15m)", "sub": "Launch TypingClub & start 15-minute focus timer", "action": "focus_typingclub", "badge": "Focus 15m"},
        {"keys": "tryhackme hack cyber security 20", "title": "Focus: TryHackMe (20m)", "sub": "Launch TryHackMe & start 20-minute focus timer", "action": "focus_tryhackme", "badge": "Focus 20m"},
        {"keys": "ielts vocab vocabulary soz test quiz", "title": "IELTS Vocabulary Gate", "sub": "Test one spaced-repetition IELTS word right now", "action": "trigger_vocab_gate", "badge": "IELTS"},
        {"keys": "telegram chat messages xabar", "title": "Open Telegram", "sub": "Launch Telegram Desktop", "action": "open_telegram", "badge": "App"},
        {"keys": "lock screen sleep display", "title": "Lock Screen", "sub": "Lock KDE Plasma session", "action": "lock_screen", "badge": "System"},
        {"keys": "work focus coding routine ish", "title": "Routine: Work Focus", "sub": "Performance power, DND & Reduce Interruptions ON", "action": "routine::work", "badge": "Routine"},
        {"keys": "study focus pomodoro read dars", "title": "Routine: Study Focus (25m)", "sub": "DND, Reduce Interruptions & 25m Deep Study timer", "action": "routine::study", "badge": "Routine"},
        {"keys": "night rest sleep tun kecha", "title": "Routine: Night Mode", "sub": "Warm Night Light, Power Saver, 30% volume & DND", "action": "routine::night", "badge": "Routine"},
        {"keys": "meeting call zoom majlis", "title": "Routine: Meeting Ready", "sub": "DND, 65% volume & mic unmuted", "action": "routine::meeting", "badge": "Routine"},
        {"keys": "normal reset mode oddiy", "title": "Routine: Normal Mode", "sub": "Restore DND Off, Night Light Off & Balanced power", "action": "routine::normal", "badge": "Routine"},
        {"keys": "reduce interruptions focus urgent banner notifications", "title": "Toggle Reduce Interruptions", "sub": "Show top-center banners only for urgent alerts", "action": "reduce_interruptions", "badge": "Focus"},
        {"keys": "foundation api sdk local http server", "title": "Foundation Models API", "sub": "View localhost 127.0.0.1:8765 AI SDK status", "action": "foundation_info", "badge": "API", "dev_only": "1"},
        {"keys": "system cpu ram battery telemetry status", "title": "System Telemetry", "sub": "Live CPU, memory & battery usage", "action": "telemetry_card", "badge": "System"},
    )

    def __init__(
        self,
        profiler: SystemProfiler,
        fx_store: CurrencyRateStore | None = None,
        memory: MemoryEngine | None = None,
        intents: AppIntentsEngine | None = None,
        developer_mode: bool = False,
    ) -> None:
        self.profiler = profiler
        self.fx_store = fx_store or _DEFAULT_FX
        self.memory = memory
        self.intents = intents or AppIntentsEngine()
        self.developer_mode = bool(developer_mode)
        dirs = [Path.home() / "Desktop", Path.home() / "Documents", Path.home() / "Downloads"]
        if self.developer_mode:
            dirs.append(Path.home() / "Projects")
        self._quick_dirs = [d for d in dirs if d.exists()]

    def _find_fast_files(self, query_low: str, limit: int = 3) -> list[dict[str, Any]]:
        if len(query_low) < 2:
            return []
        hits: list[dict[str, Any]] = []
        for root in self._quick_dirs:
            try:
                with os.scandir(root) as it:
                    for entry in it:
                        if entry.name.startswith("."):
                            continue
                        if query_low in entry.name.lower():
                            hits.append(
                                {
                                    "kind": "file",
                                    "title": entry.name,
                                    "subtitle": str(Path(entry.path).parent).replace(str(Path.home()), "~"),
                                    "badge": "Folder" if entry.is_dir() else "File",
                                    "action_type": "open_path",
                                    "action_payload": entry.path,
                                }
                            )
                            if len(hits) >= limit:
                                return hits
            except OSError:
                continue
        return hits

    def search(self, query: str, max_items: int = 7) -> list[dict[str, Any]]:
        q = query.strip()
        if not q:
            return []
        q_low = q.lower()
        results: list[dict[str, Any]] = []

        # 1. Currency conversion (e.g. '100 USD to UZS', '100$ uzs')
        fx = parse_currency_query(q, store=self.fx_store)
        if fx and fx.get("ok"):
            results.append(
                {
                    "kind": "currency",
                    "title": fx["formatted"],
                    "subtitle": f"{_format_num(fx['amount'])} {fx['from_currency']}  •  {fx['rate_text']} ({fx['source']})",
                    "badge": "Currency",
                    "action_type": "copy",
                    "action_payload": fx["formatted"],
                    "hero_card": {
                        "category": f"CURRENCY • {fx['source'].upper()}",
                        "title": f"{_format_num(fx['amount'])} {fx['from_currency']} → {fx['to_currency']}",
                        "main_value": fx["formatted"],
                        "subtitle": fx["rate_text"],
                    },
                }
            )

        # 2. Unit conversion
        unit = parse_unit_query(q)
        if unit and unit.get("ok"):
            results.append(
                {
                    "kind": "unit",
                    "title": unit["output"],
                    "subtitle": f"{unit['input']}  •  {unit['category']}",
                    "badge": unit["category"],
                    "action_type": "copy",
                    "action_payload": unit["output"],
                }
            )

        # 3. Calculator
        calc = evaluate_math(q)
        if calc and calc.get("ok"):
            results.append(
                {
                    "kind": "math",
                    "title": f"= {calc['formatted']}",
                    "subtitle": f"{calc['expression']}  •  Press Enter to copy",
                    "badge": "Calculator",
                    "action_type": "copy",
                    "action_payload": calc["formatted"],
                }
            )

        # 4. Direct Clock card trigger if asking time
        if any(tok in q_low for tok in ("soat", "time", "clock", "vaqt")):
            clk = resolve_time_query(q)
            results.append(
                {
                    "kind": "clock",
                    "title": f"{clk['time_hm']}  •  {clk['city']}",
                    "subtitle": f"{clk['weekday']}, {clk['date_str']} ({clk['utc_offset']})",
                    "badge": "Clock",
                    "action_type": "clock_card",
                    "action_payload": q,
                }
            )

        # 5. Instant KDE Apps
        app_hits: list[tuple[int, dict[str, Any]]] = []
        for app in self.profiler.discover_apps():
            name_low = app.name.lower()
            id_low = app.desktop_id.lower()
            score = 0
            if name_low.startswith(q_low) or id_low.startswith(q_low):
                score = 3
            elif any(part.startswith(q_low) for part in name_low.split()):
                score = 2
            elif q_low in name_low or q_low in app.generic_name.lower():
                score = 1
            if score > 0:
                app_hits.append(
                    (
                        score,
                        {
                            "kind": "app",
                            "title": app.name,
                            "subtitle": app.generic_name or app.desktop_id,
                            "badge": "App",
                            "icon_name": app.icon,
                            "icon_path": resolve_app_icon_path(app.icon),
                            "action_type": "launch_app",
                            "action_payload": app.name,
                        },
                    )
                )
        app_hits.sort(key=lambda x: (-x[0], x[1]["title"].lower()))
        results.extend(item for _, item in app_hits[:3])

        # 6. Quick System Commands (token-prefix match ignoring prepositions/question filler words)
        _STOPWORDS = {
            "how", "many", "much", "what", "why", "when", "where", "who", "which",
            "can", "you", "the", "and", "for", "with", "in", "to", "is", "are", "on",
            "of", "from", "into", "a", "an", "mode", "app", "show", "open", "turn",
            "nima", "qancha", "qanday", "necha", "kim", "uchun", "va", "bu", "men",
            "sen", "ega", "rejim", "och", "yoq", "korsat",
        }
        q_tokens = [w for w in re.findall(r"[a-z0-9_]+", q_low) if w not in _STOPWORDS and (len(w) >= 3 or w in {"bt", "ps"})]
        for act in self._QUICK_ACTIONS:
            if act.get("dev_only") and not self.developer_mode:
                continue
            if not q_tokens:
                continue
            key_tokens = re.findall(r"[a-z0-9_]+", (act["keys"] + " " + act["title"]).lower())
            matched = (
                all(any(kt.startswith(w) for kt in key_tokens) for w in q_tokens)
                if len(q_tokens) >= 2
                else any(kt.startswith(q_tokens[0]) for kt in key_tokens)
            )
            if matched:
                results.append(
                    {
                        "kind": "command",
                        "title": act["title"],
                        "subtitle": act["sub"],
                        "badge": act["badge"],
                        "action_type": act["action"],
                        "action_payload": q,
                    }
                )

        # 7. Instant Apple Writing & Quick Note prefixes
        m_wr = re.match(r"^(proofread|rewrite|summarize|translate|compose)\s*:?\s+(.+)$", q, re.I)
        if m_wr:
            results.insert(
                0,
                {
                    "kind": "command",
                    "title": f"{m_wr.group(1).capitalize()}: \"{m_wr.group(2).strip()[:40]}\"",
                    "subtitle": "Apple Writing Tools • Refine & copy result",
                    "badge": "Writing",
                    "action_type": "writing_tool",
                    "action_payload": f"{m_wr.group(1).lower()}::{m_wr.group(2).strip()}",
                },
            )
        m_note = re.match(r"^(?:note|eslatma)\s*:\s*(.+)$", q, re.I)
        if m_note:
            results.insert(
                0,
                {
                    "kind": "command",
                    "title": f"Save Note: \"{m_note.group(1).strip()[:42]}\"",
                    "subtitle": "Save directly to ~/Documents/Notes",
                    "badge": "Notes",
                    "action_type": "save_note",
                    "action_payload": m_note.group(1).strip(),
                },
            )

        # 8. Fast Local Files + VS Code Projects + Browser Tabs/Bookmarks + Personal Memory RAG
        results.extend(self._find_fast_files(q_low, limit=2))
        if len(q_low) >= 2:
            for proj in self.intents.discover_vscode_projects():
                if q_low in proj["name"].lower() or q_low in proj["path"].lower():
                    results.append(
                        {
                            "kind": "app",
                            "title": f"VS Code: {proj['name']}",
                            "subtitle": proj["path"].replace(str(Path.home()), "~"),
                            "badge": "VS Code",
                            "icon_name": "code-oss",
                            "icon_path": resolve_app_icon_path("code-oss") or resolve_app_icon_path("visual-studio-code"),
                            "action_type": "open_vscode",
                            "action_payload": proj["path"],
                        }
                    )
                    if len(results) >= max_items:
                        break
            for bm in self.intents.discover_browser_items():
                if q_low in bm["title"].lower() or q_low in bm["url"].lower():
                    b_icon = "firefox" if bm["source"] == "Firefox" else "chromium"
                    results.append(
                        {
                            "kind": "file",
                            "title": bm["title"],
                            "subtitle": bm["url"][:56],
                            "badge": bm["source"],
                            "icon_name": b_icon,
                            "icon_path": resolve_app_icon_path(b_icon),
                            "action_type": "open_url",
                            "action_payload": bm["url"],
                        }
                    )
                    if len(results) >= max_items:
                        break
            for dev in self.intents.list_bluetooth_devices():
                if q_low in dev["name"].lower():
                    state_txt = "Connected (click to disconnect)" if dev["connected"] else "Paired (click to connect)"
                    results.append(
                        {
                            "kind": "command",
                            "title": f"Bluetooth: {dev['name']}",
                            "subtitle": state_txt,
                            "badge": "Bluetooth",
                            "action_type": "bt_toggle",
                            "action_payload": dev["name"],
                        }
                    )
            for note in self.intents.discover_notes(q_low):
                results.append(
                    {
                        "kind": "file",
                        "title": f"Note: {note['title']}",
                        "subtitle": note["preview"][:56],
                        "badge": "Note",
                        "action_type": "open_path",
                        "action_payload": note["path"],
                    }
                )
                if len(results) >= max_items:
                    break
            if any(k in q_low for k in ("clip", "copy", "paste", "bufer")):
                for clip in self.intents.get_clipboard_history(limit=4):
                    results.append(
                        {
                            "kind": "file",
                            "title": clip.replace("\n", " ")[:48],
                            "subtitle": "Clipboard History • Press Enter to copy",
                            "badge": "Clipboard",
                            "action_type": "copy",
                            "action_payload": clip,
                        }
                    )
                    if len(results) >= max_items:
                        break
        if self.memory is not None and len(q_low) >= 3:
            try:
                from navox.core.native_bridge import search_docs_sqlite_native

                native_docs = search_docs_sqlite_native(str(self.memory.db_path), q, limit=2)
                for doc in (native_docs or [])[:1]:
                    p = str(doc.get("path") or "")
                    if p:
                        results.append(
                            {
                                "kind": "file",
                                "title": Path(p).name,
                                "subtitle": p.replace(str(Path.home()), "~"),
                                "badge": "Doc",
                                "action_type": "open_path",
                                "action_payload": p,
                            }
                        )
                mem = self.memory.search_memory(q)
                for f in (mem.get("facts") or [])[:1]:
                    results.append(
                        {
                            "kind": "file",
                            "title": f"{f['key']}: {f['value'][:44]}",
                            "subtitle": f"Personal Memory • {f.get('category', 'general')}",
                            "badge": "Memory",
                            "action_type": "copy",
                            "action_payload": str(f["value"]),
                        }
                    )
                if native_docs is None:
                    for doc in (mem.get("documents") or [])[:1]:
                        p = str(doc.get("file_path") or "")
                        if p:
                            results.append(
                                {
                                    "kind": "file",
                                    "title": Path(p).name,
                                    "subtitle": p.replace(str(Path.home()), "~"),
                                    "badge": "Doc",
                                    "action_type": "open_path",
                                    "action_payload": p,
                                }
                            )
            except Exception:
                pass

        # 9. Always offer Ask Navox AI cleanly (and promote it first for natural-language questions)
        ai_item = {
            "kind": "ai",
            "title": f"Ask Navox AI: \"{q[:48]}\"",
            "subtitle": "Open conversation & respond",
            "badge": "Ask AI",
            "action_type": "ask_ai",
            "action_payload": q,
        }
        has_calc_hit = any(r.get("kind") in {"currency", "unit", "math"} for r in results)
        words_raw = q_low.split()
        is_natural_question = bool(words_raw) and (
            words_raw[0] in {"how", "what", "why", "when", "where", "who", "explain", "nima", "qancha", "qanday", "necha", "kim", "nega"}
            or (len(words_raw) >= 3 and not has_calc_hit)
        )
        if not results or is_natural_question:
            results = [ai_item] + results[: max(0, max_items - 1)]
        else:
            results = results[: max(1, max_items - 1)] + [ai_item]
        return results[:max_items]
