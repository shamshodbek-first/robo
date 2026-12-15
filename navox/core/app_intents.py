"""KDE / Linux App Intents: MPRIS Media, Bluetooth, Wi-Fi, VS Code Recent Workspaces, and Browser Tabs/Bookmarks."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import time
from typing import Any
from urllib.parse import quote, unquote, urlparse
import urllib.request


def _run_cmd(argv: list[str], timeout: float = 5.0) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()
    except Exception as exc:
        return 1, "", str(exc)


class AppIntentsEngine:
    """Native system & app intents avoiding brittle GUI clicking for media, connectivity, IDE, and browser."""

    def __init__(self) -> None:
        self._vscode_cache: tuple[float, list[dict[str, str]]] = (0.0, [])
        self._browser_cache: tuple[float, list[dict[str, str]]] = (0.0, [])
        self._bt_cache: tuple[float, list[dict[str, Any]]] = (0.0, [])
        self._clip_cache: tuple[float, list[str]] = (0.0, [])
        self.notes_dir = Path.home() / "Documents" / "Notes"

    # ------------------------------------------------------------------
    # Media / MPRIS (Spotify, VLC, Chrome, Firefox)
    # ------------------------------------------------------------------
    def get_now_playing(self) -> dict[str, Any]:
        if not shutil.which("playerctl"):
            return {"ok": False, "error": "playerctl not installed."}
        rc, out, _ = _run_cmd(
            ["playerctl", "-a", "metadata", "--format", "{{playerName}}||{{status}}||{{title}}||{{artist}}||{{album}}"],
            timeout=2.5,
        )
        players: list[dict[str, str]] = []
        if rc == 0 and out:
            for line in out.splitlines():
                parts = line.split("||")
                if len(parts) >= 5:
                    players.append(
                        {
                            "player": parts[0].strip(),
                            "status": parts[1].strip(),
                            "title": parts[2].strip(),
                            "artist": parts[3].strip(),
                            "album": parts[4].strip(),
                        }
                    )
        if not players:
            return {"ok": True, "active": False, "title": "Nothing Playing", "summary": "No active MPRIS media player."}
        active = next((p for p in players if p["status"].lower() == "playing"), players[0])
        return {
            "ok": True,
            "active": True,
            **active,
            "all_players": players,
        }

    @staticmethod
    def _resolve_top_youtube_watch_url(query: str) -> str:
        search_url = f"https://www.youtube.com/results?search_query={quote(query)}"
        try:
            req = urllib.request.Request(
                search_url,
                headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/130.0.0.0 Safari/537.36"},
            )
            with urllib.request.urlopen(req, timeout=2.5) as resp:
                html = resp.read(300_000).decode("utf-8", errors="ignore")
            m = re.search(r'"videoId"\s*:\s*"([A-Za-z0-9_-]{11})"', html)
            if m:
                return f"https://www.youtube.com/watch?v={m.group(1)}"
        except Exception:
            pass
        return search_url

    def play_media(self, query: str = "", app: str = "spotify") -> dict[str, Any]:
        """Universal music & media launcher/player via MPRIS / Spotify URI / YouTube / YouTube Music."""
        clean = (query or "").strip()
        target_app = (app or "spotify").strip().lower()

        if target_app in {"youtube", "yt", "video"}:
            url = self._resolve_top_youtube_watch_url(clean) if clean else "https://www.youtube.com/"
            if shutil.which("xdg-open"):
                subprocess.Popen(["xdg-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                return {"ok": True, "app": "youtube", "url": url, "query": clean}
            return {"ok": False, "error": "xdg-open not available to launch YouTube."}

        if target_app in {"youtube_music", "ytmusic", "yt_music", "music.youtube"}:
            ytm_url = f"https://music.youtube.com/search?q={quote(clean)}" if clean else "https://music.youtube.com/"
            if shutil.which("xdg-open"):
                subprocess.Popen(["xdg-open", ytm_url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                return {"ok": True, "app": "youtube-music", "url": ytm_url, "query": clean}
            return {"ok": False, "error": "xdg-open not available to launch YouTube Music."}

        if not clean:
            if shutil.which("playerctl"):
                rc, _, err = _run_cmd(["playerctl", "play"], timeout=2.0)
                if rc == 0:
                    return {"ok": True, "action": "play"}
                return {"ok": False, "error": err or "No active MPRIS player."}
            return {"ok": False, "error": "Nothing specified to play."}

        has_spotify = (
            shutil.which("spotify")
            or Path("/var/lib/flatpak/exports/share/applications/com.spotify.Client.desktop").exists()
        )
        if target_app in {"spotify", "music", ""} and has_spotify:
            uri = f"spotify:search:{quote(clean)}"
            opened = False
            if shutil.which("playerctl"):
                rc_open, _, _ = _run_cmd(["playerctl", "-p", "spotify", "open", uri], timeout=2.5)
                opened = rc_open == 0
            if not opened and shutil.which("xdg-open"):
                subprocess.Popen(["xdg-open", uri], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                opened = True
            return {
                "ok": opened,
                "app": "spotify",
                "uri": uri,
                "query": clean,
                "note": "Opened Spotify search URI. Wait ~1.5s then focus_window('spotify') and capture_screen(show_grid=True) to click Play if playback hasn't started automatically.",
            }

        ytm_url = f"https://music.youtube.com/search?q={quote(clean)}"
        if shutil.which("xdg-open"):
            subprocess.Popen(["xdg-open", ytm_url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            return {"ok": True, "app": "youtube-music", "url": ytm_url, "query": clean}
        return {"ok": False, "error": "Neither Spotify nor xdg-open available."}

    # ------------------------------------------------------------------
    # Bluetooth (bluetoothctl)
    # ------------------------------------------------------------------
    def list_bluetooth_devices(self, max_age: float = 20.0) -> list[dict[str, Any]]:
        now = time.monotonic()
        if (now - self._bt_cache[0]) < max_age:
            return self._bt_cache[1]
        if not shutil.which("bluetoothctl"):
            return []
        rc, out, _ = _run_cmd(["bluetoothctl", "devices"], timeout=3.0)
        devices: list[dict[str, Any]] = []
        if rc == 0 and out:
            for line in out.splitlines():
                if line.startswith("Device "):
                    parts = line.split(" ", 2)
                    if len(parts) >= 3:
                        mac, name = parts[1].strip(), parts[2].strip()
                        connected = False
                        rc_i, info_out, _ = _run_cmd(["bluetoothctl", "info", mac], timeout=2.0)
                        if rc_i == 0:
                            connected = "Connected: yes" in info_out
                        devices.append({"mac": mac, "name": name, "connected": connected})
        self._bt_cache = (now, devices)
        return devices

    def control_bluetooth(self, action: str = "status", device: str = "") -> dict[str, Any]:
        if not shutil.which("bluetoothctl"):
            return {"ok": False, "error": "bluetoothctl not installed."}
        act = (action or "status").strip().lower()
        self._bt_cache = (0.0, [])
        if act in {"on", "enable"}:
            if shutil.which("rfkill"):
                _run_cmd(["rfkill", "unblock", "bluetooth"], timeout=2.0)
            rc, out, err = _run_cmd(["bluetoothctl", "power", "on"], timeout=4.0)
            return {"ok": rc == 0, "action": "on", "output": out, "error": err or None}
        if act in {"off", "disable"}:
            rc, out, err = _run_cmd(["bluetoothctl", "power", "off"], timeout=4.0)
            return {"ok": rc == 0, "action": "off", "output": out, "error": err or None}

        if act == "toggle" and not device.strip():
            _, show_out, _ = _run_cmd(["bluetoothctl", "show"], timeout=2.5)
            powered = "Powered: yes" in show_out
            if not powered:
                if shutil.which("rfkill"):
                    _run_cmd(["rfkill", "unblock", "bluetooth"], timeout=2.0)
                rc, out, err = _run_cmd(["bluetoothctl", "power", "on"], timeout=4.0)
                return {"ok": rc == 0, "action": "on", "output": out, "error": err or None}
            rc, out, err = _run_cmd(["bluetoothctl", "power", "off"], timeout=4.0)
            return {"ok": rc == 0, "action": "off", "output": out, "error": err or None}

        devices = self.list_bluetooth_devices(max_age=0.0)
        if act in {"connect", "disconnect", "toggle"} and device.strip():
            q = device.strip().lower()
            target = next((d for d in devices if q in d["name"].lower() or q == d["mac"].lower()), None)
            if not target:
                return {"ok": False, "error": f"Bluetooth device matching '{device}' not found.", "devices": devices}
            sub = act
            if act == "toggle":
                sub = "disconnect" if target["connected"] else "connect"
            if sub == "connect":
                if shutil.which("rfkill"):
                    _run_cmd(["rfkill", "unblock", "bluetooth"], timeout=2.0)
                _run_cmd(["bluetoothctl", "power", "on"], timeout=3.0)
            rc, out, err = _run_cmd(["bluetoothctl", sub, target["mac"]], timeout=10.0)
            self._bt_cache = (0.0, [])
            return {"ok": rc == 0, "action": sub, "device": target["name"], "mac": target["mac"], "output": out, "error": err or None}

        _, show_out, _ = _run_cmd(["bluetoothctl", "show"], timeout=2.5)
        powered = "Powered: yes" in show_out
        return {"ok": True, "powered": powered, "devices": devices}

    # ------------------------------------------------------------------
    # Wi-Fi (nmcli)
    # ------------------------------------------------------------------
    def control_wifi(self, action: str = "status", network: str = "") -> dict[str, Any]:
        if not shutil.which("nmcli"):
            return {"ok": False, "error": "nmcli not installed."}
        act = (action or "status").strip().lower()
        if act in {"on", "enable"}:
            rc, out, err = _run_cmd(["nmcli", "radio", "wifi", "on"], timeout=4.0)
            return {"ok": rc == 0, "action": "on", "output": out, "error": err or None}
        if act in {"off", "disable"}:
            rc, out, err = _run_cmd(["nmcli", "radio", "wifi", "off"], timeout=4.0)
            return {"ok": rc == 0, "action": "off", "output": out, "error": err or None}
        if act == "list":
            rc, out, err = _run_cmd(["nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY", "dev", "wifi", "list"], timeout=8.0)
            nets = []
            for line in out.splitlines():
                parts = line.split(":")
                if len(parts) >= 3 and parts[1].strip():
                    nets.append({"active": parts[0] == "*", "ssid": parts[1], "signal": parts[2]})
            return {"ok": rc == 0, "networks": nets[:10], "error": err or None}
        if act == "connect" and network.strip():
            rc, out, err = _run_cmd(["nmcli", "dev", "wifi", "connect", network.strip()], timeout=12.0)
            return {"ok": rc == 0, "connected": network.strip(), "output": out, "error": err or None}

        rc, radio, _ = _run_cmd(["nmcli", "radio", "wifi"], timeout=2.5)
        _, dev_out, _ = _run_cmd(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "dev"], timeout=2.5)
        wifi_conns = [l for l in dev_out.splitlines() if ":wifi:" in l]
        return {"ok": rc == 0, "wifi_enabled": radio.strip().lower() == "enabled", "connections": wifi_conns}

    # ------------------------------------------------------------------
    # VS Code Recent Projects & Workspaces
    # ------------------------------------------------------------------
    def discover_vscode_projects(self, max_age: float = 30.0) -> list[dict[str, str]]:
        now = time.monotonic()
        if (now - self._vscode_cache[0]) < max_age:
            return self._vscode_cache[1]

        found: list[dict[str, str]] = []
        seen: set[str] = set()
        for cfg_dir in ("Code - OSS", "Code", "Cursor", "VSCodium"):
            db_path = Path.home() / ".config" / cfg_dir / "User/globalStorage/state.vscdb"
            if not db_path.is_file():
                continue
            try:
                con = sqlite3.connect(f"file:{db_path}?mode=ro&immutable=1", uri=True)
                row = con.execute(
                    "SELECT value FROM ItemTable WHERE key='history.recentlyOpenedPathsList'"
                ).fetchone()
                con.close()
                if row and row[0]:
                    entries = json.loads(row[0]).get("entries") or []
                    for ent in entries[:25]:
                        uri = ent.get("folderUri") or ent.get("fileUri") or ""
                        if uri.startswith("file://"):
                            fpath = unquote(urlparse(uri).path)
                            if fpath and fpath not in seen and Path(fpath).exists():
                                seen.add(fpath)
                                found.append(
                                    {
                                        "name": Path(fpath).name,
                                        "path": fpath,
                                        "source": cfg_dir,
                                    }
                                )
            except Exception:
                continue

        projects_dir = Path.home() / "Projects"
        if projects_dir.is_dir():
            try:
                for d in sorted(projects_dir.iterdir()):
                    p = str(d)
                    if d.is_dir() and not d.name.startswith(".") and p not in seen:
                        seen.add(p)
                        found.append({"name": d.name, "path": p, "source": "~/Projects"})
            except OSError:
                pass

        self._vscode_cache = (now, found)
        return found

    def open_vscode_project(self, project_name: str) -> dict[str, Any]:
        q = (project_name or "").strip().lower()
        if not q:
            return {"ok": False, "error": "Empty project name."}
        projects = self.discover_vscode_projects(max_age=10.0)
        match = next(
            (p for p in projects if p["name"].lower() == q),
            next((p for p in projects if q in p["name"].lower() or q in p["path"].lower()), None),
        )
        target = match["path"] if match else (project_name if Path(project_name).expanduser().exists() else "")
        if not target:
            return {"ok": False, "error": f"No VS Code project matching '{project_name}' found."}

        code_bin = shutil.which("code-oss") or shutil.which("code") or shutil.which("codium")
        if not code_bin:
            return {"ok": False, "error": "VS Code binary not found."}
        subprocess.Popen([code_bin, target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return {"ok": True, "opened": target, "name": Path(target).name, "binary": os.path.basename(code_bin)}

    # ------------------------------------------------------------------
    # Browser Bookmarks, History & Open Browser Windows
    # ------------------------------------------------------------------
    def _walk_chromium_bookmarks(self, node: Any, out: list[dict[str, str]]) -> None:
        if isinstance(node, dict):
            if node.get("type") == "url" and node.get("url"):
                out.append({"title": str(node.get("name") or node["url"]), "url": str(node["url"]), "source": "Bookmark"})
            for ch in node.get("children") or []:
                self._walk_chromium_bookmarks(ch, out)
        elif isinstance(node, list):
            for it in node:
                self._walk_chromium_bookmarks(it, out)

    def discover_browser_items(self, max_age: float = 30.0) -> list[dict[str, str]]:
        now = time.monotonic()
        if (now - self._browser_cache[0]) < max_age:
            return self._browser_cache[1]

        items: list[dict[str, str]] = []
        seen_urls: set[str] = set()

        def _add(title: str, url: str, src: str) -> None:
            if not url or url in seen_urls or not url.startswith(("http://", "https://")):
                return
            seen_urls.add(url)
            items.append({"title": (title or url).strip()[:80], "url": url, "source": src})

        # Chromium / Chrome bookmarks
        for base in (Path.home() / ".config/google-chrome", Path.home() / ".config/chromium"):
            if not base.is_dir():
                continue
            for bm_file in base.glob("*/Bookmarks"):
                try:
                    raw = json.loads(bm_file.read_text(encoding="utf-8"))
                    bm_list: list[dict[str, str]] = []
                    self._walk_chromium_bookmarks(raw.get("roots"), bm_list)
                    for b in bm_list[:80]:
                        _add(b["title"], b["url"], "Bookmark")
                except Exception:
                    continue

        # Firefox recent pages & bookmarks (immutable read avoids DB lock cleanly!)
        ff_dir = Path.home() / ".mozilla/firefox"
        if ff_dir.is_dir():
            for places in ff_dir.glob("*/places.sqlite"):
                try:
                    con = sqlite3.connect(f"file:{places}?mode=ro&immutable=1", uri=True)
                    rows = con.execute(
                        "SELECT title, url FROM moz_places WHERE title IS NOT NULL AND hidden=0 ORDER BY frecency DESC, last_visit_date DESC LIMIT 50"
                    ).fetchall()
                    con.close()
                    for title, url in rows:
                        _add(str(title), str(url), "Firefox")
                except Exception:
                    continue

        self._browser_cache = (now, items)
        return items

    # ------------------------------------------------------------------
    # Clipboard History (KDE Klipper D-Bus)
    # ------------------------------------------------------------------
    def get_clipboard_history(self, limit: int = 8, max_age: float = 3.0) -> list[str]:
        now = time.monotonic()
        if (now - self._clip_cache[0]) < max_age:
            return self._clip_cache[1][:limit]
        qdbus = shutil.which("qdbus6") or shutil.which("qdbus")
        if not qdbus:
            return []
        history: list[str] = []
        seen: set[str] = set()
        for idx in range(min(12, max(1, limit))):
            rc, out, _ = _run_cmd([qdbus, "org.kde.klipper", "/klipper", "getClipboardHistoryItem", str(idx)], timeout=1.2)
            txt = out.strip()
            if rc != 0 or not txt:
                break
            if txt not in seen:
                seen.add(txt)
                history.append(txt[:240])
        self._clip_cache = (now, history)
        return history[:limit]

    # ------------------------------------------------------------------
    # Git & Developer Repos (~/Projects)
    # ------------------------------------------------------------------
    def discover_git_repos(self) -> list[dict[str, Any]]:
        repos: list[dict[str, Any]] = []
        projects_dir = Path.home() / "Projects"
        if not projects_dir.is_dir() or not shutil.which("git"):
            return repos
        try:
            for d in sorted(projects_dir.iterdir()):
                if d.is_dir() and (d / ".git").exists():
                    rc_b, branch, _ = _run_cmd(["git", "-C", str(d), "rev-parse", "--abbrev-ref", "HEAD"], timeout=1.5)
                    rc_s, st, _ = _run_cmd(["git", "-C", str(d), "status", "--porcelain"], timeout=1.5)
                    dirty = len([l for l in st.splitlines() if l.strip()]) if rc_s == 0 else 0
                    repos.append(
                        {
                            "name": d.name,
                            "path": str(d),
                            "branch": branch if rc_b == 0 and branch else "main",
                            "dirty": dirty,
                        }
                    )
        except OSError:
            pass
        return repos

    def git_project_status(self, project_name: str = "") -> dict[str, Any]:
        if not shutil.which("git"):
            return {"ok": False, "error": "git not installed."}
        repos = self.discover_git_repos()
        if not repos:
            return {"ok": True, "repos": [], "summary": "No git repositories found in ~/Projects."}
        q = (project_name or "").strip().lower()
        target = next((r for r in repos if q and q in r["name"].lower()), repos[0]) if q else None
        if target:
            _, log_out, _ = _run_cmd(["git", "-C", target["path"], "log", "-n", "3", "--oneline"], timeout=2.0)
            commits = [l.strip() for l in log_out.splitlines() if l.strip()]
            return {"ok": True, "repo": target, "recent_commits": commits}
        return {"ok": True, "repos": repos[:8]}

    # ------------------------------------------------------------------
    # Docker Containers
    # ------------------------------------------------------------------
    def control_docker(self, action: str = "status", container: str = "") -> dict[str, Any]:
        if not shutil.which("docker"):
            return {"ok": False, "error": "docker CLI not installed."}
        act = (action or "status").strip().lower()
        if act in {"start", "stop", "restart"} and container.strip():
            rc, out, err = _run_cmd(["docker", act, container.strip()], timeout=12.0)
            return {"ok": rc == 0, "action": act, "container": container.strip(), "output": out, "error": err or None}

        rc, out, err = _run_cmd(["docker", "ps", "-a", "--format", "{{.Names}}||{{.State}}||{{.Status}}||{{.Image}}"], timeout=4.0)
        if rc != 0:
            return {"ok": False, "error": err or "Docker daemon unavailable (is docker service running?)."}
        items: list[dict[str, str]] = []
        for line in out.splitlines():
            parts = line.split("||")
            if len(parts) >= 4:
                items.append({"name": parts[0], "state": parts[1], "status": parts[2], "image": parts[3]})
        return {"ok": True, "containers": items[:12], "count": len(items)}

    # ------------------------------------------------------------------
    # Power Profile, Night Light & Session Lock (KDE Plasma 6)
    # ------------------------------------------------------------------
    def control_power_profile(self, profile: str = "") -> dict[str, Any]:
        bin_p = shutil.which("powerprofilesctl")
        if not bin_p:
            return {"ok": False, "error": "powerprofilesctl not installed."}
        cmd_prefix = ["/usr/bin/python3", bin_p] if Path("/usr/bin/python3").exists() else [bin_p]
        clean = (profile or "").strip().lower()
        aliases = {"saver": "power-saver", "eco": "power-saver", "battery": "power-saver", "perf": "performance", "fast": "performance"}
        clean = aliases.get(clean, clean)
        if clean in {"power-saver", "balanced", "performance"}:
            rc, out, err = _run_cmd([*cmd_prefix, "set", clean], timeout=3.0)
            return {"ok": rc == 0, "profile": clean, "output": out, "error": err or None}
        rc, cur, err = _run_cmd([*cmd_prefix, "get"], timeout=2.5)
        return {"ok": rc == 0, "profile": cur.strip(), "available": ["power-saver", "balanced", "performance"], "error": err or None}

    def set_night_light(self, enabled: bool | None = None, temperature: int = 3800) -> dict[str, Any]:
        qdbus = shutil.which("qdbus6") or shutil.which("qdbus")
        if enabled is None:
            if qdbus:
                rc, out, _ = _run_cmd([qdbus, "org.kde.KWin", "/org/kde/KWin/NightLight", "org.freedesktop.DBus.Properties.Get", "org.kde.KWin.NightLight", "running"], timeout=2.0)
                if rc == 0:
                    return {"ok": True, "running": out.strip().lower() == "true"}
            return {"ok": False, "error": "Night Light D-Bus check unavailable."}

        if shutil.which("kwriteconfig6"):
            _run_cmd(["kwriteconfig6", "--file", "kwinrc", "--group", "NightColor", "--key", "Active", "true" if enabled else "false"], timeout=2.0)
            _run_cmd(["kwriteconfig6", "--file", "kwinrc", "--group", "NightColor", "--key", "NightTemperature", str(max(2000, min(6500, int(temperature))))], timeout=2.0)
        if qdbus:
            _run_cmd([qdbus, "org.kde.KWin", "/KWin", "reconfigure"], timeout=2.5)
            if enabled:
                _run_cmd([qdbus, "org.kde.KWin", "/org/kde/KWin/NightLight", "preview", str(max(2000, min(6500, int(temperature))))], timeout=2.0)
            else:
                _run_cmd([qdbus, "org.kde.KWin", "/org/kde/KWin/NightLight", "stopPreview"], timeout=2.0)
        return {"ok": True, "enabled": bool(enabled), "temperature": temperature}

    def lock_screen(self) -> dict[str, Any]:
        qdbus = shutil.which("qdbus6") or shutil.which("qdbus")
        if qdbus:
            rc, _, err = _run_cmd([qdbus, "org.freedesktop.ScreenSaver", "/ScreenSaver", "Lock"], timeout=3.0)
            if rc == 0:
                return {"ok": True, "locked": True}
            return {"ok": False, "error": err or "ScreenSaver lock failed."}
        if shutil.which("loginctl"):
            rc, _, err = _run_cmd(["loginctl", "lock-session"], timeout=3.0)
            return {"ok": rc == 0, "locked": rc == 0, "error": err or None}
        return {"ok": False, "error": "No screen locker command found."}

    # ------------------------------------------------------------------
    # Telegram Quick Launch / Deep Link
    # ------------------------------------------------------------------
    def open_telegram(self, target: str = "") -> dict[str, Any]:
        clean = (target or "").strip().lstrip("@")
        if clean:
            uri = f"tg://resolve?domain={clean}"
            subprocess.Popen(["xdg-open", uri], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            return {"ok": True, "opened": uri}
        if shutil.which("gtk-launch"):
            subprocess.Popen(["gtk-launch", "org.telegram.desktop"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            return {"ok": True, "opened": "Telegram Desktop"}
        if shutil.which("telegram-desktop"):
            subprocess.Popen(["telegram-desktop"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            return {"ok": True, "opened": "telegram-desktop"}
        return {"ok": False, "error": "Telegram launcher not found."}

    # ------------------------------------------------------------------
    # Apple-Style Quick Notes (~/Documents/Notes/*.md)
    # ------------------------------------------------------------------
    def _ensure_notes_dir(self) -> None:
        self.notes_dir.mkdir(parents=True, exist_ok=True)

    def discover_notes(self, query: str = "") -> list[dict[str, str]]:
        if not self.notes_dir.is_dir():
            return []
        q = (query or "").strip().lower()
        out: list[dict[str, str]] = []
        try:
            files = sorted(self.notes_dir.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True)
        except OSError:
            return []
        for f in files[:40]:
            try:
                body = f.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            title = f.stem.replace("_", " ").replace("-", " ")
            if not q or q in title.lower() or q in body.lower():
                first_line = next((l.strip("# ").strip() for l in body.splitlines() if l.strip()), title)
                out.append({"title": title, "path": str(f), "preview": first_line[:90]})
        return out

    def note_action(self, action: str = "list", title: str = "", content: str = "", query: str = "") -> dict[str, Any]:
        self._ensure_notes_dir()
        act = (action or "list").strip().lower()
        if act in {"create", "add", "save", "write", "edit", "update", "replace"}:
            clean_title = (title or "Quick Note").strip()
            slug = "".join(c if c.isalnum() or c in "-_" else "_" for c in clean_title).strip("_") or f"note_{int(time.time())}"
            path = self.notes_dir / f"{slug[:48]}.md"
            body = content.strip() or clean_title
            stamp = time.strftime("%Y-%m-%d %H:%M")
            if path.exists() and act not in {"edit", "update", "replace"}:
                prev = path.read_text(encoding="utf-8", errors="replace").rstrip()
                path.write_text(f"{prev}\n\n## {stamp}\n{body}\n", encoding="utf-8")
            else:
                path.write_text(f"# {clean_title}\n*{stamp}*\n\n{body}\n", encoding="utf-8")
            return {"ok": True, "action": "saved", "title": clean_title, "path": str(path)}
        if act in {"delete", "remove"}:
            target_q = (title or query).strip()
            if not target_q:
                return {"ok": False, "error": "Specify note title or query to delete."}
            hits = self.discover_notes(target_q)
            if not hits:
                return {"ok": False, "error": f"Note '{target_q}' not found."}
            p = Path(hits[0]["path"])
            try:
                p.unlink()
                return {"ok": True, "action": "deleted", "title": hits[0]["title"], "path": str(p)}
            except OSError as exc:
                return {"ok": False, "error": str(exc)}
        if act == "read" and (title or query):
            hits = self.discover_notes(title or query)
            if not hits:
                return {"ok": False, "error": f"Note '{title or query}' not found."}
            txt = Path(hits[0]["path"]).read_text(encoding="utf-8", errors="replace")
            return {"ok": True, "title": hits[0]["title"], "path": hits[0]["path"], "content": txt[:4000]}
        notes = self.discover_notes(query or title)
        return {"ok": True, "notes": notes[:10], "count": len(notes)}
