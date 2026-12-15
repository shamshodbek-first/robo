"""Linux/KDE desktop, hardware, audio, brightness, clipboard, and app control tools."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import webbrowser
from pathlib import Path

import psutil

from navox.core.system_profiler import SystemProfiler
from navox.tools.safety import ConfirmationCallback


def _run_quick(cmd: list[str], timeout: float = 5.0) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except Exception as exc:
        return 1, "", str(exc)


class SystemTools:
    """Executes local Linux desktop and hardware control actions."""

    def __init__(
        self,
        profiler: SystemProfiler,
        confirm_callback: ConfirmationCallback | None = None,
        confirm_risky: bool = True,
    ) -> None:
        self.profiler = profiler
        self.confirm_callback = confirm_callback
        self.confirm_risky = confirm_risky

    def get_system_status(self) -> dict:
        snap = self.profiler.get_system_status() if hasattr(self.profiler, "get_system_status") else self.profiler.get_system_snapshot()
        return {"ok": True, "status": snap}

    def list_installed_apps(self, filter_text: str = "", limit: int = 30) -> dict:
        apps = [a for a in self.profiler.discover_apps() if not a.no_display]
        q = filter_text.strip().lower()
        if q:
            apps = [
                a
                for a in apps
                if q in a.name.lower() or q in a.desktop_id.lower() or q in a.generic_name.lower()
            ]
        return {
            "ok": True,
            "count": len(apps),
            "apps": [
                {"name": a.name, "id": a.desktop_id, "generic": a.generic_name}
                for a in apps[: max(1, min(limit, 80))]
            ],
        }

    def open_application(self, app_name: str) -> dict:
        app = self.profiler.find_app(app_name)
        env = os.environ.copy()
        # Do not force Navox's XCB override onto launched child Wayland/KDE apps
        env.pop("QT_QPA_PLATFORM", None)

        if app is not None:
            # 1. Prefer gio launch (handles DBusActivatable=true & Wayland activation cleanly)
            if shutil.which("gio") and app.path.exists():
                try:
                    proc = subprocess.run(
                        ["gio", "launch", str(app.path)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.PIPE,
                        text=True,
                        timeout=4,
                        env=env,
                    )
                    if proc.returncode == 0:
                        return {
                            "ok": True,
                            "launched": app.name,
                            "desktop_id": app.desktop_id,
                            "method": "gio-launch",
                        }
                except subprocess.TimeoutExpired:
                    return {
                        "ok": True,
                        "launched": app.name,
                        "desktop_id": app.desktop_id,
                        "method": "gio-launch-async",
                    }
                except Exception:
                    pass

            # 2. Prefer cleaned Exec argv directly (detached)
            argv = app.clean_argv
            if argv:
                try:
                    subprocess.Popen(
                        argv,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                        env=env,
                    )
                    return {"ok": True, "launched": app.name, "cmd": argv, "method": "exec"}
                except Exception as exc:
                    return {"ok": False, "error": f"Failed to launch {app.name}: {exc}"}

            # 3. Fallback gtk-launch
            if shutil.which("gtk-launch"):
                try:
                    subprocess.Popen(
                        ["gtk-launch", app.desktop_id],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                        env=env,
                    )
                    return {"ok": True, "launched": app.name, "desktop_id": app.desktop_id, "method": "gtk-launch"}
                except Exception:
                    pass

        # Fallback: direct binary in PATH
        binary = shutil.which(app_name.strip())
        if binary:
            try:
                subprocess.Popen(
                    [binary],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                    env=env,
                )
                return {"ok": True, "launched": app_name, "cmd": [binary], "method": "path_binary"}
            except Exception as exc:
                return {"ok": False, "error": f"Failed to launch binary {binary}: {exc}"}

        return {"ok": False, "error": f"Application '{app_name}' not found among installed desktop apps or PATH."}

    def list_running_apps(self, limit: int = 25) -> dict:
        from navox.core.native_bridge import list_processes_native

        cap = max(1, min(limit, 50))
        native_procs = list_processes_native(cap)
        if native_procs is not None:
            return {"ok": True, "processes": native_procs[:cap]}

        current_user = os.environ.get("USER", "")
        procs: list[dict] = []
        for p in psutil.process_iter(["pid", "name", "username", "memory_percent", "cpu_percent"]):
            try:
                info = p.info
                if current_user and info.get("username") != current_user:
                    continue
                procs.append(
                    {
                        "pid": info["pid"],
                        "name": info["name"],
                        "mem_pct": round(info.get("memory_percent") or 0.0, 1),
                    }
                )
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue

        procs.sort(key=lambda item: item["mem_pct"], reverse=True)
        return {"ok": True, "processes": procs[: max(1, min(limit, 50))]}

    def close_application(self, process_name: str) -> dict:
        from navox.core.system_profiler import APP_ALIASES

        raw_target = (process_name or "").strip().lower()
        if not raw_target:
            return {"ok": False, "error": "Empty process_name"}

        terms = [raw_target]
        for alias, mapped in APP_ALIASES.items():
            if alias == raw_target or alias in raw_target:
                terms.extend(mapped)
        # Never accidentally match Navox itself when user closes other apps
        current_user = os.environ.get("USER", "")
        my_pid = os.getpid()
        matches = []
        for p in psutil.process_iter(["pid", "name", "username", "cmdline"]):
            try:
                if p.pid == my_pid:
                    continue
                if current_user and p.info.get("username") != current_user:
                    continue
                pname = (p.info.get("name") or "").lower()
                if "navox" in pname:
                    continue
                cmd_str = " ".join(p.info.get("cmdline") or []).lower()
                if "navox" in cmd_str:
                    continue
                if any(t == pname or t in pname or t in cmd_str for t in terms):
                    matches.append(p)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue

        if not matches:
            return {"ok": False, "error": f"No running user process matching '{process_name}'"}

        if self.confirm_risky and self.confirm_callback:
            names = ", ".join(f"{m.info['name']}({m.pid})" for m in matches[:5])
            approved = self.confirm_callback(
                "Confirm Closing App",
                f"Terminate running process(es): {names}?",
            )
            if not approved:
                return {"ok": False, "cancelled": True, "message": "User cancelled closing application."}

        terminated = []
        for p in matches:
            try:
                p.terminate()
                terminated.append(p.pid)
            except Exception:
                pass
        return {"ok": bool(terminated), "terminated_pids": terminated, "query": process_name}

    def open_url(self, url: str) -> dict:
        target = url.strip()
        if not target.startswith(("http://", "https://")):
            target = "https://" + target
        if shutil.which("xdg-open"):
            subprocess.Popen(
                ["xdg-open", target],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return {"ok": True, "opened": target}
        webbrowser.open(target)
        return {"ok": True, "opened": target}

    def set_volume(self, action: str = "set", level_percent: int | None = None) -> dict:
        act = action.strip().lower()
        if act in {"get", "status"}:
            if shutil.which("pactl"):
                rc_v, out_v, err_v = _run_quick(["pactl", "get-sink-volume", "@DEFAULT_SINK@"])
                rc_m, out_m, _ = _run_quick(["pactl", "get-sink-mute", "@DEFAULT_SINK@"])
                pct_m = re.search(r"(\d+)%", out_v)
                return {
                    "ok": rc_v == 0,
                    "action": "get",
                    "volume_percent": int(pct_m.group(1)) if pct_m else None,
                    "muted": "yes" in out_m.lower() if rc_m == 0 else None,
                    "error": err_v or None,
                }
            if shutil.which("wpctl"):
                rc, out, err = _run_quick(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"])
                m = re.search(r"([0-9]+(?:\.[0-9]+)?)", out)
                pct = round(float(m.group(1)) * 100) if m else None
                return {"ok": rc == 0, "action": "get", "volume_percent": pct, "muted": "[MUTED]" in out, "error": err or None}
            return {"ok": False, "error": "Neither pactl nor wpctl found."}

        if shutil.which("pactl"):
            if act == "mute":
                rc, _, err = _run_quick(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "1"])
            elif act == "unmute":
                rc, _, err = _run_quick(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "0"])
            elif act == "up":
                step = level_percent if level_percent is not None else 10
                rc, _, err = _run_quick(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"+{step}%"])
            elif act == "down":
                step = level_percent if level_percent is not None else 10
                rc, _, err = _run_quick(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"-{step}%"])
            else:
                val = max(0, min(150, int(level_percent if level_percent is not None else 50)))
                rc, _, err = _run_quick(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{val}%"])
            return {"ok": rc == 0, "action": act, "level_percent": level_percent, "error": err or None}

        if shutil.which("wpctl"):
            if act in {"mute", "unmute"}:
                flag = "1" if act == "mute" else "0"
                rc, _, err = _run_quick(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", flag])
            elif act == "up":
                rc, _, err = _run_quick(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "10%+"])
            elif act == "down":
                rc, _, err = _run_quick(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "10%-"])
            else:
                val = max(0.0, min(1.5, float(level_percent or 50) / 100.0))
                rc, _, err = _run_quick(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{val:.2f}"])
            return {"ok": rc == 0, "action": act, "level_percent": level_percent, "error": err or None}

        return {"ok": False, "error": "Neither pactl nor wpctl found."}

    def set_brightness(self, action: str = "set", level_percent: int | None = None) -> dict:
        if not shutil.which("brightnessctl"):
            return {"ok": False, "error": "brightnessctl not installed."}
        act = action.strip().lower()
        if act in {"get", "status"}:
            rc, out, err = _run_quick(["brightnessctl", "-m"])
            m = re.search(r",(\d+)%,", out)
            return {
                "ok": rc == 0,
                "action": "get",
                "brightness_percent": int(m.group(1)) if m else None,
                "output": out,
                "error": err or None,
            }
        if act == "up":
            step = level_percent if level_percent is not None else 10
            arg = f"+{step}%"
        elif act == "down":
            step = level_percent if level_percent is not None else 10
            arg = f"{step}%-"
        else:
            val = max(5, min(100, int(level_percent if level_percent is not None else 60)))
            arg = f"{val}%"
        rc, out, err = _run_quick(["brightnessctl", "set", arg])
        return {"ok": rc == 0, "output": out, "error": err or None}

    def media_control(self, action: str) -> dict:
        if not shutil.which("playerctl"):
            return {"ok": False, "error": "playerctl not installed."}
        mapping = {
            "play": "play",
            "pause": "pause",
            "play_pause": "play-pause",
            "next": "next",
            "previous": "previous",
            "stop": "stop",
        }
        cmd_arg = mapping.get(action.strip().lower(), "play-pause")
        rc, out, err = _run_quick(["playerctl", cmd_arg])
        return {"ok": rc == 0, "action": cmd_arg, "output": out, "error": err or None}

    def clipboard_action(self, action: str = "read", text: str = "") -> dict:
        from navox.core.native_bridge import clipboard_get_native, clipboard_set_native

        act = action.strip().lower()
        if act in {"write", "copy", "set"}:
            if clipboard_set_native(text):
                return {"ok": True, "action": "copy", "method": "native_qt"}
            if shutil.which("wl-copy"):
                proc = subprocess.run(["wl-copy"], input=text, text=True, capture_output=True)
                return {"ok": proc.returncode == 0, "action": "copy"}
            if shutil.which("xclip"):
                proc = subprocess.run(["xclip", "-selection", "clipboard"], input=text, text=True, capture_output=True)
                return {"ok": proc.returncode == 0, "action": "copy"}
            return {"ok": False, "error": "No clipboard write utility (wl-copy/xclip) found."}

        native_txt = clipboard_get_native(primary=False)
        if native_txt:
            return {"ok": True, "action": "paste", "text": native_txt[:4000], "method": "native_qt"}
        if shutil.which("wl-paste"):
            rc, out, err = _run_quick(["wl-paste", "--no-newline"])
            return {"ok": rc == 0, "text": out[:4000], "error": err or None}
        if shutil.which("xclip"):
            rc, out, err = _run_quick(["xclip", "-o", "-selection", "clipboard"])
            return {"ok": rc == 0, "text": out[:4000], "error": err or None}
        return {"ok": False, "error": "No clipboard read utility (wl-paste/xclip) found."}

    def send_notification(self, title: str, message: str) -> dict:
        if not shutil.which("notify-send"):
            return {"ok": False, "error": "notify-send not installed."}
        rc, _, err = _run_quick(["notify-send", "-a", "Navox AI", title, message])
        return {"ok": rc == 0, "error": err or None}

    @staticmethod
    def _read_kde_dnd_inhibited() -> bool | None:
        if not shutil.which("qdbus6"):
            return None
        rc, out, _ = _run_quick(
            [
                "qdbus6",
                "org.kde.plasmashell",
                "/org/freedesktop/Notifications",
                "org.freedesktop.DBus.Properties.Get",
                "org.freedesktop.Notifications",
                "Inhibited",
            ]
        )
        if rc != 0:
            return None
        low = out.strip().lower()
        if low == "true":
            return True
        if low == "false":
            return False
        return None

    def set_do_not_disturb(self, enabled: bool = True) -> dict:
        """Enable or disable KDE Plasma 6 Do Not Disturb (notifications inhibited) cleanly."""
        target = bool(enabled)
        if not shutil.which("qdbus6"):
            return {"ok": False, "error": "qdbus6 not installed."}
        before = self._read_kde_dnd_inhibited()
        if before is None:
            return {"ok": False, "error": "Could not read KDE Plasma Notifications Inhibited state."}
        if before == target:
            return {"ok": True, "do_not_disturb": target, "changed": False}
        rc, _, err = _run_quick(
            [
                "qdbus6",
                "org.kde.kglobalaccel",
                "/component/plasmashell",
                "org.kde.kglobalaccel.Component.invokeShortcut",
                "toggle do not disturb",
            ]
        )
        if rc != 0:
            return {"ok": False, "do_not_disturb": before, "error": err or "invokeShortcut failed"}
        time.sleep(0.25)
        after = self._read_kde_dnd_inhibited()
        return {
            "ok": after == target,
            "do_not_disturb": after if after is not None else before,
            "changed": after != before,
            "error": None if after == target else f"Expected DND={target}, got {after}",
        }
