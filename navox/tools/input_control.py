"""Pro-grade Wayland & X11 virtual mouse/keyboard controller with human-like smooth pointer motion."""

from __future__ import annotations

import math
import random
import shutil
import subprocess
import time

from evdev import AbsInfo, UInput, ecodes as e

from navox.core.native_bridge import NativeInputEngine

_SPECIAL_KEYS: dict[str, int] = {
    "ctrl": e.KEY_LEFTCTRL,
    "control": e.KEY_LEFTCTRL,
    "lctrl": e.KEY_LEFTCTRL,
    "rctrl": e.KEY_RIGHTCTRL,
    "alt": e.KEY_LEFTALT,
    "lalt": e.KEY_LEFTALT,
    "ralt": e.KEY_RIGHTALT,
    "shift": e.KEY_LEFTSHIFT,
    "lshift": e.KEY_LEFTSHIFT,
    "rshift": e.KEY_RIGHTSHIFT,
    "super": e.KEY_LEFTMETA,
    "meta": e.KEY_LEFTMETA,
    "win": e.KEY_LEFTMETA,
    "cmd": e.KEY_LEFTMETA,
    "enter": e.KEY_ENTER,
    "return": e.KEY_ENTER,
    "esc": e.KEY_ESC,
    "escape": e.KEY_ESC,
    "tab": e.KEY_TAB,
    "space": e.KEY_SPACE,
    "backspace": e.KEY_BACKSPACE,
    "delete": e.KEY_DELETE,
    "del": e.KEY_DELETE,
    "home": e.KEY_HOME,
    "end": e.KEY_END,
    "pageup": e.KEY_PAGEUP,
    "pagedown": e.KEY_PAGEDOWN,
    "up": e.KEY_UP,
    "down": e.KEY_DOWN,
    "left": e.KEY_LEFT,
    "right": e.KEY_RIGHT,
    "capslock": e.KEY_CAPSLOCK,
    "printscreen": e.KEY_SYSRQ,
    "volumeup": e.KEY_VOLUMEUP,
    "volumedown": e.KEY_VOLUMEDOWN,
    "mute": e.KEY_MUTE,
    "playpause": e.KEY_PLAYPAUSE,
    "nextsong": e.KEY_NEXTSONG,
    "prevsong": e.KEY_PREVIOUSSONG,
    **{f"f{i}": getattr(e, f"KEY_F{i}") for i in range(1, 13)},
}

_CHAR_KEYMAP: dict[str, tuple[int, bool]] = {
    " ": (e.KEY_SPACE, False),
    "\n": (e.KEY_ENTER, False),
    "\t": (e.KEY_TAB, False),
    "-": (e.KEY_MINUS, False),
    "_": (e.KEY_MINUS, True),
    "=": (e.KEY_EQUAL, False),
    "+": (e.KEY_EQUAL, True),
    "[": (e.KEY_LEFTBRACE, False),
    "{": (e.KEY_LEFTBRACE, True),
    "]": (e.KEY_RIGHTBRACE, False),
    "}": (e.KEY_RIGHTBRACE, True),
    "\\": (e.KEY_BACKSLASH, False),
    "|": (e.KEY_BACKSLASH, True),
    ";": (e.KEY_SEMICOLON, False),
    ":": (e.KEY_SEMICOLON, True),
    "'": (e.KEY_APOSTROPHE, False),
    '"': (e.KEY_APOSTROPHE, True),
    ",": (e.KEY_COMMA, False),
    "<": (e.KEY_COMMA, True),
    ".": (e.KEY_DOT, False),
    ">": (e.KEY_DOT, True),
    "/": (e.KEY_SLASH, False),
    "?": (e.KEY_SLASH, True),
    "`": (e.KEY_GRAVE, False),
    "~": (e.KEY_GRAVE, True),
    "!": (e.KEY_1, True),
    "@": (e.KEY_2, True),
    "#": (e.KEY_3, True),
    "$": (e.KEY_4, True),
    "%": (e.KEY_5, True),
    "^": (e.KEY_6, True),
    "&": (e.KEY_7, True),
    "*": (e.KEY_8, True),
    "(": (e.KEY_9, True),
    ")": (e.KEY_0, True),
}

for _ch in "abcdefghijklmnopqrstuvwxyz":
    _kc = getattr(e, f"KEY_{_ch.upper()}")
    _CHAR_KEYMAP[_ch] = (_kc, False)
    _CHAR_KEYMAP[_ch.upper()] = (_kc, True)

for _d in "0123456789":
    _CHAR_KEYMAP[_d] = (getattr(e, f"KEY_{_d}"), False)

_ABS_MAX = 65535


def _detect_screen_size() -> tuple[int, int]:
    try:
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance()
        if app is not None and app.primaryScreen() is not None:
            geo = app.primaryScreen().geometry()
            return max(640, geo.width()), max(480, geo.height())
    except Exception:
        pass
    return 1920, 1080


def generate_human_curve(
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    steps: int = 24,
) -> list[tuple[int, int]]:
    """Generate a natural minimum-jerk Bezier mouse trajectory between two points."""
    dist = math.hypot(x1 - x0, y1 - y0)
    if dist < 4:
        return [(x1, y1)]
    steps = max(10, min(36, int(dist / 28) + 12))

    # Slight natural perpendicular arc offset like a human wrist motion
    nx = -(y1 - y0) / dist
    ny = (x1 - x0) / dist
    arc = min(42.0, dist * 0.08) * random.choice([-1.0, 1.0]) * random.uniform(0.35, 0.95)
    cx = (x0 + x1) / 2.0 + nx * arc
    cy = (y0 + y1) / 2.0 + ny * arc

    points: list[tuple[int, int]] = []
    for i in range(1, steps + 1):
        u = i / float(steps)
        # Minimum-jerk easing: 10u^3 - 15u^4 + 6u^5 (zero start & end velocity)
        t = (10 * u**3) - (15 * u**4) + (6 * u**5)
        px = ((1 - t) ** 2) * x0 + 2 * (1 - t) * t * cx + (t**2) * x1
        py = ((1 - t) ** 2) * y0 + 2 * (1 - t) * t * cy + (t**2) * y1
        points.append((round(px), round(py)))
    points[-1] = (x1, y1)
    return points


class WaylandInputController:
    """Controls mouse pointer with natural human motion and keyboard natively on Wayland via /dev/uinput."""

    def __init__(self) -> None:
        self._mouse_ui: UInput | None = None
        self._kbd_ui: UInput | None = None
        w, h = _detect_screen_size()
        self._cur_x = w // 2
        self._cur_y = h // 2
        self.last_click_px: tuple[int, int] | None = None
        self._native = NativeInputEngine(w, h)

    def _ensure_mouse(self) -> UInput:
        if self._mouse_ui is None:
            caps = {
                e.EV_KEY: [e.BTN_LEFT, e.BTN_RIGHT, e.BTN_MIDDLE],
                e.EV_ABS: [
                    (e.ABS_X, AbsInfo(value=0, min=0, max=_ABS_MAX, fuzz=0, flat=0, resolution=0)),
                    (e.ABS_Y, AbsInfo(value=0, min=0, max=_ABS_MAX, fuzz=0, flat=0, resolution=0)),
                ],
                e.EV_REL: [e.REL_WHEEL, e.REL_HWHEEL],
            }
            self._mouse_ui = UInput(caps, name="navox-virtual-pointer", bustype=e.BUS_USB)
            # Wait for KDE KWin / libinput to attach the virtual pointer before first move/click
            time.sleep(0.22)
        return self._mouse_ui

    def _ensure_kbd(self) -> UInput:
        if self._kbd_ui is None:
            all_keys = sorted(
                set(_SPECIAL_KEYS.values())
                | {kc for kc, _ in _CHAR_KEYMAP.values()}
            )
            self._kbd_ui = UInput({e.EV_KEY: all_keys}, name="navox-virtual-keyboard", bustype=e.BUS_USB)
            time.sleep(0.22)
        return self._kbd_ui

    def close(self) -> None:
        if self._native is not None:
            self._native.close()
        for dev in (self._mouse_ui, self._kbd_ui):
            if dev is not None:
                try:
                    dev.close()
                except Exception:
                    pass
        self._mouse_ui = None
        self._kbd_ui = None

    @staticmethod
    def parse_shortcut(shortcut: str) -> list[int]:
        parts = [p.strip().lower() for p in shortcut.replace("-", "+").split("+") if p.strip()]
        codes: list[int] = []
        for p in parts:
            if p in _SPECIAL_KEYS:
                codes.append(_SPECIAL_KEYS[p])
            elif p in _CHAR_KEYMAP:
                codes.append(_CHAR_KEYMAP[p][0])
            else:
                raise ValueError(f"Unknown key token: {p}")
        return codes

    def get_screen_resolution(self) -> dict:
        w, h = _detect_screen_size()
        return {"ok": True, "width": w, "height": h, "cursor": [self._cur_x, self._cur_y]}

    def _write_abs(self, ui: UInput, px: int, py: int, w: int, h: int) -> None:
        abs_x = int((px / max(1, w - 1)) * _ABS_MAX)
        abs_y = int((py / max(1, h - 1)) * _ABS_MAX)
        ui.write(e.EV_ABS, e.ABS_X, abs_x)
        ui.write(e.EV_ABS, e.ABS_Y, abs_y)
        ui.syn()
        self._cur_x, self._cur_y = px, py

    def _resolve_xy(self, x: float, y: float, normalized: bool = False) -> tuple[int, int, int, int]:
        w, h = _detect_screen_size()
        if normalized:
            px = round((max(0.0, min(1000.0, float(x))) / 1000.0) * (w - 1))
            py = round((max(0.0, min(1000.0, float(y))) / 1000.0) * (h - 1))
        else:
            px = int(x)
            py = int(y)
        return max(0, min(w - 1, px)), max(0, min(h - 1, py)), w, h

    def mouse_move(self, x: float, y: float, human_like: bool = True, normalized: bool = False) -> dict:
        tx, ty, w, h = self._resolve_xy(x, y, normalized=normalized)
        if self._native.active:
            self._native.set_screen_size(w, h)
            if self._native.move(tx, ty, human_like=human_like):
                self._cur_x, self._cur_y = tx, ty
                return {"ok": True, "x": tx, "y": ty, "screen": f"{w}x{h}"}
        try:
            ui = self._ensure_mouse()
            if human_like:
                path = generate_human_curve(self._cur_x, self._cur_y, tx, ty)
                step_delay = min(0.015, 0.24 / max(1, len(path)))
                for px, py in path:
                    self._write_abs(ui, max(0, min(w - 1, px)), max(0, min(h - 1, py)), w, h)
                    time.sleep(step_delay)
            self._write_abs(ui, tx, ty, w, h)
            return {"ok": True, "x": tx, "y": ty, "screen": f"{w}x{h}"}
        except Exception as exc:
            return {"ok": False, "error": f"Mouse move failed: {exc}"}

    def mouse_click(
        self,
        button: str = "left",
        x: float | None = None,
        y: float | None = None,
        double_click: bool = False,
        normalized: bool = False,
    ) -> dict:
        btn_map = {"left": e.BTN_LEFT, "right": e.BTN_RIGHT, "middle": e.BTN_MIDDLE}
        btn_code = btn_map.get(button.strip().lower())
        if btn_code is None:
            return {"ok": False, "error": f"Unknown button: {button}"}

        if x is not None and y is not None:
            mv = self.mouse_move(x, y, human_like=True, normalized=normalized)
            if not mv.get("ok"):
                return mv
            time.sleep(0.09)

        if self._native.active and self._native.click(btn_code, self._cur_x, self._cur_y, double_click=double_click, move_first=False):
            self.last_click_px = (self._cur_x, self._cur_y)
            return {"ok": True, "button": button, "x": self._cur_x, "y": self._cur_y, "double_click": double_click}

        try:
            ui = self._ensure_mouse()
            clicks = 2 if double_click else 1
            for _ in range(clicks):
                ui.write(e.EV_KEY, btn_code, 1)
                ui.syn()
                time.sleep(0.045)
                ui.write(e.EV_KEY, btn_code, 0)
                ui.syn()
                if clicks == 2:
                    time.sleep(0.07)
            self.last_click_px = (self._cur_x, self._cur_y)
            return {"ok": True, "button": button, "x": self._cur_x, "y": self._cur_y, "double_click": double_click}
        except Exception as exc:
            return {"ok": False, "error": f"Mouse click failed: {exc}"}

    def mouse_scroll(self, amount: int = 3, direction: str = "down") -> dict:
        steps = max(1, min(30, abs(int(amount))))
        delta = -1 if direction.strip().lower() in {"down", "past", "below"} else 1
        if self._native.active and self._native.scroll(delta, steps):
            return {"ok": True, "direction": direction, "steps": steps}
        try:
            ui = self._ensure_mouse()
            for _ in range(steps):
                ui.write(e.EV_REL, e.REL_WHEEL, delta)
                ui.syn()
                time.sleep(0.035)
            return {"ok": True, "direction": direction, "steps": steps}
        except Exception as exc:
            return {"ok": False, "error": f"Mouse scroll failed: {exc}"}

    def mouse_drag(
        self, start_x: float, start_y: float, end_x: float, end_y: float, normalized: bool = False
    ) -> dict:
        sx, sy, w, h = self._resolve_xy(start_x, start_y, normalized=normalized)
        ex, ey, _, _ = self._resolve_xy(end_x, end_y, normalized=normalized)
        if self._native.active:
            self._native.set_screen_size(w, h)
            if self._native.drag(sx, sy, ex, ey):
                self._cur_x, self._cur_y = ex, ey
                return {"ok": True, "from": [sx, sy], "to": [ex, ey]}
        mv1 = self.mouse_move(sx, sy, human_like=True, normalized=False)
        if not mv1.get("ok"):
            return mv1
        time.sleep(0.06)
        try:
            ui = self._ensure_mouse()
            ui.write(e.EV_KEY, e.BTN_LEFT, 1)
            ui.syn()
            time.sleep(0.06)
            for px, py in generate_human_curve(sx, sy, ex, ey):
                self._write_abs(ui, max(0, min(w - 1, px)), max(0, min(h - 1, py)), w, h)
                time.sleep(0.014)
            time.sleep(0.04)
            ui.write(e.EV_KEY, e.BTN_LEFT, 0)
            ui.syn()
            return {"ok": True, "from": [sx, sy], "to": [ex, ey]}
        except Exception as exc:
            return {"ok": False, "error": f"Mouse drag failed: {exc}"}

    def keyboard_press(self, shortcut: str) -> dict:
        try:
            codes = self.parse_shortcut(shortcut)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        if not codes:
            return {"ok": False, "error": "Empty shortcut"}

        if self._native.active and self._native.key_combo(codes):
            return {"ok": True, "pressed": shortcut}

        try:
            ui = self._ensure_kbd()
            for code in codes:
                ui.write(e.EV_KEY, code, 1)
            ui.syn()
            time.sleep(0.045)
            for code in reversed(codes):
                ui.write(e.EV_KEY, code, 0)
            ui.syn()
            return {"ok": True, "pressed": shortcut}
        except Exception as exc:
            return {"ok": False, "error": f"Key press failed: {exc}"}

    def keyboard_type(self, text: str, press_enter: bool = False, clear_first: bool = False) -> dict:
        if not text:
            return {"ok": False, "error": "Empty text"}

        if clear_first:
            self.keyboard_press("ctrl+a")
            time.sleep(0.03)
            self.keyboard_press("backspace")
            time.sleep(0.04)

        if any(ord(c) > 127 or c not in _CHAR_KEYMAP for c in text):
            from navox.core.native_bridge import clipboard_set_native

            copied = clipboard_set_native(text)
            if not copied and shutil.which("wl-copy"):
                try:
                    subprocess.run(["wl-copy"], input=text, text=True, check=True, timeout=3)
                    copied = True
                except Exception:
                    copied = False
            if copied:
                time.sleep(0.03)
                res = self.keyboard_press("ctrl+v")
                if press_enter and res.get("ok"):
                    time.sleep(0.05)
                    self.keyboard_press("enter")
                return {"ok": res.get("ok", False), "method": "clipboard_paste", "chars": len(text)}
            return {"ok": False, "error": "Non-ASCII clipboard copy failed."}

        if self._native.active and self._native.type_ascii(text, press_enter=press_enter):
            return {"ok": True, "method": "uinput_native", "chars": len(text), "enter": press_enter}

        try:
            ui = self._ensure_kbd()
            for ch in text:
                code, shift = _CHAR_KEYMAP[ch]
                if shift:
                    ui.write(e.EV_KEY, e.KEY_LEFTSHIFT, 1)
                ui.write(e.EV_KEY, code, 1)
                ui.syn()
                ui.write(e.EV_KEY, code, 0)
                if shift:
                    ui.write(e.EV_KEY, e.KEY_LEFTSHIFT, 0)
                ui.syn()
                time.sleep(random.uniform(0.012, 0.026))
            if press_enter:
                time.sleep(0.04)
                self.keyboard_press("enter")
            return {"ok": True, "method": "uinput_keys", "chars": len(text), "enter": press_enter}
        except Exception as exc:
            return {"ok": False, "error": f"Keyboard type failed: {exc}"}
