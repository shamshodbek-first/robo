"""System profiling and installed application discovery for Linux/KDE."""

from __future__ import annotations

import configparser
import difflib
import os
import platform
import re
import shlex
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

import psutil

APP_DIRS = [
    Path.home() / ".local/share/applications",
    Path.home() / ".local/share/flatpak/exports/share/applications",
    Path("/var/lib/flatpak/exports/share/applications"),
    Path("/usr/local/share/applications"),
    Path("/usr/share/applications"),
]

# Common spoken aliases -> desktop app / binary hints (Uzbek + English)
APP_ALIASES: dict[str, list[str]] = {
    "vs code": ["code-oss", "visual studio code", "code"],
    "vscode": ["code-oss", "visual studio code", "code"],
    "code": ["code-oss", "visual studio code"],
    "brauzer": ["firefox", "google-chrome", "chromium", "brave"],
    "browser": ["firefox", "google-chrome", "chromium", "brave"],
    "chrome": ["google-chrome", "chromium"],
    "terminal": ["konsole", "kitty", "alacritty", "wezterm", "gnome-terminal"],
    "konsol": ["konsole"],
    "fayl menejer": ["dolphin", "nautilus", "thunar"],
    "files": ["dolphin", "nautilus", "thunar"],
    "sozlamalar": ["systemsettings", "kcm"],
    "settings": ["systemsettings"],
    "arduino": ["arduino", "arduino-ide"],
    "telegram": ["telegram", "org.telegram.desktop"],
    "musiqa": ["mixxx", "vlc", "elisa", "spotify"],
    "kalkulyator": ["kcalc", "gnome-calculator"],
    "calculator": ["kcalc", "gnome-calculator"],
}

_FIELD_CODE_RE = re.compile(r"\s+%[fFuUdDnNickvm]")


@dataclass
class DesktopApp:
    """Represents a discoverable desktop application."""

    desktop_id: str
    name: str
    generic_name: str
    exec_cmd: str
    icon: str = ""
    categories: str = ""
    keywords: str = ""
    terminal: bool = False
    no_display: bool = False
    path: Path = field(default_factory=Path)

    @property
    def clean_argv(self) -> list[str]:
        cleaned = _FIELD_CODE_RE.sub("", self.exec_cmd).strip()
        try:
            argv = shlex.split(cleaned)
        except ValueError:
            argv = cleaned.split()
        while argv and argv[-1] == "--":
            argv.pop()
        return argv


def _read_os_pretty_name() -> str:
    os_release = Path("/etc/os-release")
    if os_release.exists():
        for line in os_release.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("PRETTY_NAME="):
                return line.split("=", 1)[1].strip().strip('"')
    return f"{platform.system()} {platform.release()}"


def _parse_desktop_file(desktop_file: Path) -> DesktopApp | None:
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read(desktop_file, encoding="utf-8")
    except Exception:
        return None
    if "Desktop Entry" not in parser:
        return None

    entry = parser["Desktop Entry"]
    if entry.get("Type", "Application") != "Application":
        return None
    if entry.get("Hidden", "false").lower() == "true":
        return None

    name = entry.get("Name", "").strip()
    exec_cmd = entry.get("Exec", "").strip()
    if not name or not exec_cmd:
        return None

    return DesktopApp(
        desktop_id=desktop_file.stem,
        name=name,
        generic_name=entry.get("GenericName", "").strip(),
        exec_cmd=exec_cmd,
        icon=entry.get("Icon", "").strip(),
        categories=entry.get("Categories", "").strip(),
        keywords=entry.get("Keywords", "").strip(),
        terminal=entry.get("Terminal", "false").lower() == "true",
        no_display=entry.get("NoDisplay", "false").lower() == "true",
        path=desktop_file,
    )


_ICON_PATH_CACHE: dict[str, str] = {}


def resolve_app_icon_path(icon_name: str) -> str:
    """Fast resolver from .desktop Icon= name to an existing PNG/SVG icon file."""
    key = (icon_name or "").strip()
    if not key:
        return ""
    if key in _ICON_PATH_CACHE:
        return _ICON_PATH_CACHE[key]
    p = Path(key).expanduser()
    if p.is_file():
        _ICON_PATH_CACHE[key] = str(p)
        return str(p)

    search_roots = (
        Path.home() / ".local/share/icons/hicolor",
        Path("/usr/share/icons/hicolor"),
        Path("/usr/share/icons/breeze/apps"),
        Path("/usr/share/icons/Adwaita"),
    )
    sizes = ("scalable/apps", "256x256/apps", "256x256@2/apps", "128x128/apps", "64x64/apps", "48x48/apps", "48", "32", "64")
    for root in search_roots:
        if not root.exists():
            continue
        for sub in sizes:
            base = root / sub
            if not base.is_dir():
                continue
            for ext in ("png", "svg"):
                cand = base / f"{key}.{ext}"
                if cand.is_file():
                    _ICON_PATH_CACHE[key] = str(cand)
                    return str(cand)
    for ext in ("png", "svg", "xpm"):
        cand = Path("/usr/share/pixmaps") / f"{key}.{ext}"
        if cand.is_file():
            _ICON_PATH_CACHE[key] = str(cand)
            return str(cand)

    _ICON_PATH_CACHE[key] = ""
    return ""


class SystemProfiler:
    """Gathers live OS, hardware, and installed app awareness for the agent."""

    def __init__(self, app_dirs: Iterable[Path] | None = None) -> None:
        self.app_dirs = list(app_dirs) if app_dirs is not None else list(APP_DIRS)
        self._apps_cache: list[DesktopApp] | None = None

    def discover_apps(self, force_refresh: bool = False) -> list[DesktopApp]:
        if self._apps_cache is not None and not force_refresh:
            return self._apps_cache

        if self.app_dirs == APP_DIRS:
            from navox.core.native_bridge import scan_desktop_apps_native

            native_items = scan_desktop_apps_native()
            if native_items:
                apps = []
                for item in native_items:
                    icon_key = str(item.get("icon") or "").strip()
                    icon_path = str(item.get("icon_path") or "").strip()
                    if icon_key and icon_path:
                        _ICON_PATH_CACHE[icon_key] = icon_path
                    apps.append(
                        DesktopApp(
                            desktop_id=str(item.get("desktop_id") or ""),
                            name=str(item.get("name") or ""),
                            generic_name=str(item.get("generic_name") or ""),
                            exec_cmd=str(item.get("exec_cmd") or ""),
                            icon=icon_key,
                            categories=str(item.get("categories") or ""),
                            keywords=str(item.get("keywords") or ""),
                            terminal=bool(item.get("terminal")),
                            no_display=bool(item.get("no_display")),
                            path=Path(str(item.get("path") or "")),
                        )
                    )
                self._apps_cache = apps
                return apps

        seen_ids: set[str] = set()
        apps: list[DesktopApp] = []
        for directory in self.app_dirs:
            if not directory.exists():
                continue
            for desktop_file in sorted(directory.glob("*.desktop")):
                if desktop_file.stem in seen_ids:
                    continue
                parsed = _parse_desktop_file(desktop_file)
                if parsed is None:
                    continue
                seen_ids.add(desktop_file.stem)
                apps.append(parsed)

        self._apps_cache = apps
        return apps

    def find_app(self, query: str) -> DesktopApp | None:
        """Fuzzy-match a user-spoken app name to an installed DesktopApp."""
        apps = self.discover_apps()
        q = query.strip().lower()
        if not q:
            return None

        candidates = [q]
        for alias, targets in APP_ALIASES.items():
            if alias == q or alias in q:
                candidates.extend(targets)

        # 1. Exact desktop_id or exact display name match
        for cand in candidates:
            for app in apps:
                if app.desktop_id.lower() == cand or app.name.lower() == cand:
                    return app

        # 2. Substring match prioritizing visible GUI apps
        scored: list[tuple[float, DesktopApp]] = []
        for app in apps:
            haystack = " ".join(
                [app.name.lower(), app.desktop_id.lower(), app.generic_name.lower(), app.keywords.lower()]
            )
            best = 0.0
            for cand in candidates:
                if cand in app.name.lower() or cand in app.desktop_id.lower():
                    best = max(best, 0.92 if not app.no_display else 0.78)
                elif cand in haystack:
                    best = max(best, 0.76)
                ratio = max(
                    difflib.SequenceMatcher(None, cand, app.name.lower()).ratio(),
                    difflib.SequenceMatcher(None, cand, app.desktop_id.lower()).ratio(),
                )
                best = max(best, ratio)
            if best >= 0.55:
                if not app.no_display:
                    best += 0.05
                scored.append((best, app))

        if not scored:
            return None
        scored.sort(key=lambda item: item[0], reverse=True)
        return scored[0][1]

    def get_system_snapshot(self) -> dict:
        """Return structured live telemetry and environment info (C++ fast path with psutil fallback)."""
        from navox.core.native_bridge import get_telemetry_native

        native_tel = get_telemetry_native()
        if native_tel is not None:
            cpu_cores = native_tel.get("cpu_cores") or os.cpu_count() or 1
            cpu_pct = native_tel.get("cpu_percent", 0.0)
            ram_total_gb = native_tel.get("ram_total_gb", 0.0)
            ram_used_gb = native_tel.get("ram_used_gb", 0.0)
            ram_pct = native_tel.get("ram_percent", 0.0)
            disk_free_gb = native_tel.get("disk_free_gb", 0.0)
            bat_pct = native_tel.get("battery_percent")
            bat_plugged = native_tel.get("battery_plugged")
            cpu_temp_c = native_tel.get("cpu_temp_c")
            uptime_sec = native_tel.get("uptime_seconds")
        else:
            mem = psutil.virtual_memory()
            disk = psutil.disk_usage(str(Path.home()))
            battery = psutil.sensors_battery()
            cpu_cores = psutil.cpu_count(logical=True)
            cpu_pct = psutil.cpu_percent(interval=0.1)
            ram_total_gb = round(mem.total / (1024**3), 2)
            ram_used_gb = round(mem.used / (1024**3), 2)
            ram_pct = mem.percent
            disk_free_gb = round(disk.free / (1024**3), 1)
            bat_pct = round(battery.percent, 1) if battery else None
            bat_plugged = battery.power_plugged if battery else None
            cpu_temp_c = None
            uptime_sec = None

        home = Path.home()
        user_dirs = [
            name
            for name in ("Desktop", "Documents", "Downloads", "Projects", "Pictures", "Music", "Videos")
            if (home / name).exists()
        ]
        tools_available = [
            cmd
            for cmd in (
                "pactl",
                "wpctl",
                "brightnessctl",
                "playerctl",
                "spectacle",
                "notify-send",
                "wl-copy",
                "xdg-open",
                "konsole",
                "code-oss",
                "firefox",
                "git",
                "python3",
                "ollama",
            )
            if shutil.which(cmd)
        ]

        return {
            "os": _read_os_pretty_name(),
            "kernel": platform.release(),
            "arch": platform.machine(),
            "hostname": platform.node(),
            "user": os.environ.get("USER", home.name),
            "home_dir": str(home),
            "desktop": os.environ.get("XDG_CURRENT_DESKTOP", "Unknown"),
            "session_type": os.environ.get("XDG_SESSION_TYPE", "Unknown"),
            "shell": os.environ.get("SHELL", "/bin/bash"),
            "cpu_cores": cpu_cores,
            "cpu_percent": cpu_pct,
            "cpu_temp_c": cpu_temp_c,
            "ram_total_gb": ram_total_gb,
            "ram_used_gb": ram_used_gb,
            "ram_percent": ram_pct,
            "disk_free_gb": disk_free_gb,
            "battery_percent": bat_pct,
            "battery_plugged": bat_plugged,
            "uptime_seconds": uptime_sec,
            "user_dirs": user_dirs,
            "available_cli_tools": tools_available,
            "installed_gui_apps_count": len([a for a in self.discover_apps() if not a.no_display]),
        }

    def build_system_context_summary(self, max_apps: int = 70) -> str:
        """Build concise system awareness text to inject into the LLM system prompt."""
        snap = self.get_system_snapshot()
        visible_apps = [a for a in self.discover_apps() if not a.no_display]
        app_names = ", ".join(f"{a.name} ({a.desktop_id})" for a in visible_apps[:max_apps])
        bat = (
            f"{snap['battery_percent']}% ({'charging' if snap['battery_plugged'] else 'on battery'})"
            if snap["battery_percent"] is not None
            else "AC/Desktop"
        )
        return (
            f"LAPTOP PROFILE:\n"
            f"- OS: {snap['os']} ({snap['arch']}, kernel {snap['kernel']})\n"
            f"- Desktop: {snap['desktop']} on {snap['session_type']}\n"
            f"- User: {snap['user']} | Home: {snap['home_dir']}\n"
            f"- Hardware: {snap['cpu_cores']} CPU threads, RAM {snap['ram_used_gb']}/{snap['ram_total_gb']} GB, "
            f"Free Disk {snap['disk_free_gb']} GB, Battery: {bat}\n"
            f"- Key Directories in Home: {', '.join(snap['user_dirs'])}\n"
            f"- Installed CLI tools: {', '.join(snap['available_cli_tools'])}\n"
            f"- Sample Installed GUI Apps ({len(visible_apps)} total): {app_names}\n"
        )
