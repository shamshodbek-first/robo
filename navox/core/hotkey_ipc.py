"""Unix socket IPC + native Wayland evdev Global Hotkey listener (Alt+Space / Super+A)."""

from __future__ import annotations

import fcntl
import json
import os
import selectors
import socket
import threading
import time
from pathlib import Path
from typing import Callable


def default_socket_path() -> Path:
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    base = Path(runtime) if runtime else Path("/tmp")
    return base / f"navox-ai-{os.getuid()}.sock"


class SingleInstanceLock:
    """OS-level non-blocking flock lock preventing duplicate Navox processes."""

    def __init__(self, name: str = "navox-ai", lock_dir: Path | None = None) -> None:
        base = lock_dir or Path(os.environ.get("XDG_RUNTIME_DIR") or "/tmp")
        self.path = base / f"{name}-{os.getuid()}.lock"
        self._fh = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.path, "a+", encoding="utf-8")
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            fh.close()
            return False
        fh.seek(0)
        fh.truncate()
        fh.write(str(os.getpid()))
        fh.flush()
        self._fh = fh
        return True

    def release(self) -> None:
        if self._fh is not None:
            try:
                fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                self._fh.close()
            except OSError:
                pass
            self._fh = None


class IpcServer:
    """Listens on a local Unix socket so desktop entries/CLI flags can summon Navox."""

    def __init__(self, on_command: Callable[[dict], None], sock_path: Path | None = None) -> None:
        self.sock_path = sock_path or default_socket_path()
        self.on_command = on_command
        self._running = False
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._running:
            return
        if self.sock_path.exists():
            try:
                self.sock_path.unlink()
            except OSError:
                pass
        self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._sock.bind(str(self.sock_path))
        self._sock.listen(5)
        self._sock.settimeout(0.5)
        self._running = True
        self._thread = threading.Thread(target=self._serve, daemon=True, name="navox-ipc")
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        if self._sock:
            try:
                self._sock.close()
            except OSError:
                pass
        if self.sock_path.exists():
            try:
                self.sock_path.unlink()
            except OSError:
                pass

    def _serve(self) -> None:
        assert self._sock is not None
        while self._running:
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                try:
                    raw = conn.recv(8192).decode("utf-8", errors="replace").strip()
                    if raw:
                        payload = json.loads(raw)
                        self.on_command(payload)
                        conn.sendall(b'{"ok":true}')
                except Exception as exc:
                    try:
                        conn.sendall(json.dumps({"ok": False, "error": str(exc)}).encode("utf-8"))
                    except OSError:
                        pass


def send_ipc_command(payload: dict, sock_path: Path | None = None) -> bool:
    """Send a control command to an already-running Navox instance."""
    target = sock_path or default_socket_path()
    if not target.exists():
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(1.5)
            client.connect(str(target))
            client.sendall(json.dumps(payload).encode("utf-8"))
            resp = client.recv(1024)
            return b'"ok":true' in resp or b'"ok": true' in resp
    except OSError:
        return False


class EvdevHotkeyListener:
    """Wayland-native global hotkey & mouse selection watcher via /dev/input/event* (Alt+Space, Super+A, smart Esc)."""

    def __init__(
        self,
        on_trigger: Callable[[], None],
        debounce_sec: float = 0.45,
        on_escape: Callable[[], None] | None = None,
        on_mouse_press: Callable[[], None] | None = None,
        on_mouse_release: Callable[[], None] | None = None,
        on_any_key: Callable[[], None] | None = None,
        on_type_to_siri: Callable[[], None] | None = None,
        on_selection_key: Callable[[], None] | None = None,
        on_typing_key: Callable[[], None] | None = None,
        on_compose_hotkey: Callable[[], None] | None = None,
    ) -> None:
        self.on_trigger = on_trigger
        self.debounce_sec = debounce_sec
        self.on_escape = on_escape
        self.on_mouse_press = on_mouse_press
        self.on_mouse_release = on_mouse_release
        self.on_any_key = on_any_key
        self.on_type_to_siri = on_type_to_siri
        self.on_selection_key = on_selection_key
        self.on_typing_key = on_typing_key
        self.on_compose_hotkey = on_compose_hotkey
        self._running = False
        self._thread: threading.Thread | None = None
        self._last_trigger = 0.0
        self._last_esc = 0.0
        self._last_ctrl_tap = 0.0
        self._ctrl_solo_active = False
        self._native_watcher = None

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        try:
            from navox.core.native_bridge import (
                EVDEV_ANY_KEY,
                EVDEV_COMPOSE_HOTKEY,
                EVDEV_ESCAPE,
                EVDEV_MOUSE_PRESS,
                EVDEV_MOUSE_RELEASE,
                EVDEV_SELECTION_KEY,
                EVDEV_TRIGGER,
                EVDEV_TYPE_TO_SIRI,
                EVDEV_TYPING_KEY,
                NativeEvdevWatcher,
            )

            cb_map = {
                EVDEV_TRIGGER: self.on_trigger,
                EVDEV_ESCAPE: self.on_escape,
                EVDEV_MOUSE_PRESS: self.on_mouse_press,
                EVDEV_MOUSE_RELEASE: self.on_mouse_release,
                EVDEV_ANY_KEY: self.on_any_key,
                EVDEV_TYPE_TO_SIRI: self.on_type_to_siri,
                EVDEV_SELECTION_KEY: self.on_selection_key,
                EVDEV_TYPING_KEY: self.on_typing_key,
                EVDEV_COMPOSE_HOTKEY: self.on_compose_hotkey,
            }

            def _on_native_ev(kind: int, _code: int) -> None:
                fn = cb_map.get(kind)
                if fn is not None:
                    fn()

            watcher = NativeEvdevWatcher(_on_native_ev, debounce_sec=self.debounce_sec)
            if watcher.start():
                self._native_watcher = watcher
                return
        except Exception:
            self._native_watcher = None
        self._thread = threading.Thread(target=self._loop, daemon=True, name="navox-hotkey")
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        if self._native_watcher is not None:
            try:
                self._native_watcher.stop()
            except Exception:
                pass
            self._native_watcher = None

    def _loop(self) -> None:
        try:
            import evdev
            from evdev import ecodes as e
        except Exception:
            return

        devices = []
        for path in evdev.list_devices():
            try:
                dev = evdev.InputDevice(path)
                keys = dev.capabilities().get(e.EV_KEY, [])
                is_kbd = e.KEY_SPACE in keys and (e.KEY_LEFTALT in keys or e.KEY_LEFTMETA in keys)
                is_ptr = e.BTN_LEFT in keys
                if is_kbd or is_ptr:
                    devices.append(dev)
                else:
                    dev.close()
            except Exception:
                continue

        if not devices:
            return

        sel = selectors.DefaultSelector()
        for dev in devices:
            sel.register(dev, selectors.EVENT_READ)

        pressed: set[int] = set()
        alt_codes = {e.KEY_LEFTALT, e.KEY_RIGHTALT}
        meta_codes = {e.KEY_LEFTMETA, e.KEY_RIGHTMETA}
        ctrl_codes = {e.KEY_LEFTCTRL, e.KEY_RIGHTCTRL}
        shift_codes = {e.KEY_LEFTSHIFT, e.KEY_RIGHTSHIFT}
        nav_codes = {
            e.KEY_LEFT,
            e.KEY_RIGHT,
            e.KEY_UP,
            e.KEY_DOWN,
            e.KEY_HOME,
            e.KEY_END,
            e.KEY_PAGEUP,
            e.KEY_PAGEDOWN,
            e.KEY_CAPSLOCK,
        }
        mod_codes = alt_codes | meta_codes | ctrl_codes | shift_codes
        prose_codes = {
            getattr(e, name)
            for name in (
                "KEY_Q", "KEY_W", "KEY_E", "KEY_R", "KEY_T", "KEY_Y", "KEY_U", "KEY_I", "KEY_O", "KEY_P",
                "KEY_A", "KEY_S", "KEY_D", "KEY_F", "KEY_G", "KEY_H", "KEY_J", "KEY_K", "KEY_L",
                "KEY_Z", "KEY_X", "KEY_C", "KEY_V", "KEY_B", "KEY_N", "KEY_M",
                "KEY_1", "KEY_2", "KEY_3", "KEY_4", "KEY_5", "KEY_6", "KEY_7", "KEY_8", "KEY_9", "KEY_0",
                "KEY_MINUS", "KEY_EQUAL", "KEY_SEMICOLON", "KEY_APOSTROPHE", "KEY_COMMA", "KEY_DOT", "KEY_SLASH",
            )
            if hasattr(e, name)
        }
        dismiss_skip_codes = mod_codes | nav_codes | {
            getattr(e, f"KEY_F{i}") for i in range(1, 13) if hasattr(e, f"KEY_F{i}")
        } | {
            getattr(e, name)
            for name in ("KEY_NUMLOCK", "KEY_SCROLLLOCK", "KEY_MUTE", "KEY_VOLUMEDOWN", "KEY_VOLUMEUP", "KEY_BRIGHTNESSDOWN", "KEY_BRIGHTNESSUP")
            if hasattr(e, name)
        }
        select_all_armed = False

        try:
            while self._running:
                events = sel.select(timeout=0.4)
                for key, _ in events:
                    dev = key.fileobj
                    try:
                        for ev in dev.read():
                            if ev.type != e.EV_KEY:
                                continue
                            if ev.code == e.BTN_LEFT:
                                if ev.value == 1 and self.on_mouse_press is not None:
                                    self.on_mouse_press()
                                elif ev.value == 0 and self.on_mouse_release is not None:
                                    self.on_mouse_release()
                                continue
                            if ev.value == 1:  # key down
                                pressed.add(ev.code)
                                if ev.code in ctrl_codes and pressed.issubset(ctrl_codes):
                                    self._ctrl_solo_active = True
                                else:
                                    self._ctrl_solo_active = False
                                is_alt_space = (ev.code == e.KEY_SPACE) and bool(pressed & alt_codes)
                                is_super_a = (ev.code == e.KEY_A) and bool(pressed & meta_codes)
                                is_compose_hk = (
                                    ev.code == e.KEY_W
                                    and bool(pressed & alt_codes)
                                    and not bool(pressed & meta_codes)
                                )
                                if is_compose_hk and self.on_compose_hotkey is not None:
                                    now = time.monotonic()
                                    if now - self._last_trigger >= self.debounce_sec:
                                        self._last_trigger = now
                                        self.on_compose_hotkey()
                                elif is_alt_space or is_super_a:
                                    now = time.monotonic()
                                    if now - self._last_trigger >= self.debounce_sec:
                                        self._last_trigger = now
                                        self.on_trigger()
                                elif ev.code == e.KEY_ESC and self.on_escape is not None:
                                    now = time.monotonic()
                                    if now - self._last_esc >= 0.25:
                                        self._last_esc = now
                                        self.on_escape()
                                elif ev.code == e.KEY_A and bool(pressed & ctrl_codes) and not bool(pressed & (alt_codes | meta_codes)):
                                    select_all_armed = True
                                elif ev.code not in mod_codes:
                                    has_cmd_mod = bool(pressed & (alt_codes | meta_codes | ctrl_codes))
                                    if not has_cmd_mod and ev.code not in dismiss_skip_codes:
                                        if self.on_any_key is not None:
                                            self.on_any_key()
                                        if ev.code in prose_codes and self.on_typing_key is not None:
                                            self.on_typing_key()
                            elif ev.value == 0:  # key up
                                had_shift = bool(pressed & shift_codes)
                                pressed.discard(ev.code)
                                if (
                                    (ev.code in shift_codes and select_all_armed)
                                    or (ev.code in nav_codes and had_shift)
                                    or (ev.code == e.KEY_A and select_all_armed)
                                ):
                                    select_all_armed = False
                                    if self.on_selection_key is not None:
                                        self.on_selection_key()
                                if ev.code in ctrl_codes and self._ctrl_solo_active and self.on_type_to_siri is not None:
                                    now = time.monotonic()
                                    if 0.05 < (now - self._last_ctrl_tap) <= 0.38 and (now - self._last_trigger) >= self.debounce_sec:
                                        self._last_ctrl_tap = 0.0
                                        self._last_trigger = now
                                        self.on_type_to_siri()
                                    else:
                                        self._last_ctrl_tap = now
                                    self._ctrl_solo_active = False
                    except OSError:
                        continue
        finally:
            sel.close()
            for dev in devices:
                try:
                    dev.close()
                except Exception:
                    pass
