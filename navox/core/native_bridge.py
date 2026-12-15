"""Python ctypes bridge to Navox's C++20 native core (LayerShellQt, ScreenShot2, LibTesseract, WebRTC AEC3, PulseAudio, uinput)."""

from __future__ import annotations

import atexit
import ctypes
import json
from pathlib import Path
from typing import Any

from navox.config import PROJECT_ROOT

_NATIVE_SO = PROJECT_ROOT / "native" / "build" / "libnavox_native.so"
_LIB: ctypes.CDLL | None = None
_LOAD_ATTEMPTED = False

# LayerShellQt::Window enums
LAYER_BACKGROUND = 0
LAYER_BOTTOM = 1
LAYER_TOP = 2
LAYER_OVERLAY = 3

ANCHOR_NONE = 0
ANCHOR_TOP = 1
ANCHOR_BOTTOM = 2
ANCHOR_LEFT = 4
ANCHOR_RIGHT = 8

KB_NONE = 0
KB_EXCLUSIVE = 1
KB_ON_DEMAND = 2


def _get_lib() -> ctypes.CDLL | None:
    global _LIB, _LOAD_ATTEMPTED
    if _LOAD_ATTEMPTED:
        return _LIB
    _LOAD_ATTEMPTED = True
    if not _NATIVE_SO.is_file():
        return None
    try:
        lib = ctypes.CDLL(str(_NATIVE_SO))
        lib.navox_free_buf.argtypes = [ctypes.c_void_p]
        lib.navox_free_buf.restype = None

        lib.navox_shutdown_native.argtypes = []
        lib.navox_shutdown_native.restype = None

        # LayerShell
        lib.navox_ls_configure.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_char_p,
        ]
        lib.navox_ls_configure.restype = ctypes.c_int

        lib.navox_ls_set_margins.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
        ]
        lib.navox_ls_set_margins.restype = ctypes.c_int

        lib.navox_ls_set_keyboard.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.navox_ls_set_keyboard.restype = ctypes.c_int

        lib.navox_ls_set_layer.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.navox_ls_set_layer.restype = ctypes.c_int

        lib.navox_ls_set_mask_frame.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
        ]
        lib.navox_ls_set_mask_frame.restype = ctypes.c_int

        lib.navox_ls_set_blur.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.navox_ls_set_blur.restype = ctypes.c_int

        lib.navox_ls_set_rounded_blur.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
        ]
        lib.navox_ls_set_rounded_blur.restype = ctypes.c_int

        # Vision & OCR
        lib.navox_capture_jpeg.argtypes = [
            ctypes.c_int,
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.POINTER(ctypes.c_uint8)),
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int),
        ]
        lib.navox_capture_jpeg.restype = ctypes.c_int

        lib.navox_capture_luma_thumb.argtypes = [
            ctypes.c_int,
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_uint8),
        ]
        lib.navox_capture_luma_thumb.restype = ctypes.c_int

        lib.navox_find_text_ocr_json.argtypes = [
            ctypes.c_char_p,
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        lib.navox_find_text_ocr_json.restype = ctypes.c_int

        # Audio DSP & PipeWire/Pulse simple I/O
        lib.navox_dsp_create.argtypes = [ctypes.c_int]
        lib.navox_dsp_create.restype = ctypes.c_void_p

        lib.navox_dsp_destroy.argtypes = [ctypes.c_void_p]
        lib.navox_dsp_destroy.restype = None

        lib.navox_dsp_set_enabled.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int]
        lib.navox_dsp_set_enabled.restype = None

        lib.navox_dsp_feed_far_pcm24k.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int]
        lib.navox_dsp_feed_far_pcm24k.restype = None

        lib.navox_dsp_clear_far.argtypes = [ctypes.c_void_p]
        lib.navox_dsp_clear_far.restype = None

        lib.navox_dsp_process_near_pcm16k.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_float),
            ctypes.POINTER(ctypes.c_float),
            ctypes.POINTER(ctypes.c_int),
        ]
        lib.navox_dsp_process_near_pcm16k.restype = ctypes.c_int

        lib.navox_compute_spectrum24.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_float),
            ctypes.POINTER(ctypes.c_float),
        ]
        lib.navox_compute_spectrum24.restype = None

        lib.navox_audio_open_capture.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_int, ctypes.c_int]
        lib.navox_audio_open_capture.restype = ctypes.c_void_p
        lib.navox_audio_read.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int]
        lib.navox_audio_read.restype = ctypes.c_int
        lib.navox_audio_open_playback.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_int, ctypes.c_int]
        lib.navox_audio_open_playback.restype = ctypes.c_void_p
        lib.navox_audio_write.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int]
        lib.navox_audio_write.restype = ctypes.c_int
        lib.navox_audio_drain.argtypes = [ctypes.c_void_p]
        lib.navox_audio_drain.restype = ctypes.c_int
        lib.navox_audio_close.argtypes = [ctypes.c_void_p]
        lib.navox_audio_close.restype = None

        # Native uinput
        lib.navox_input_create.argtypes = [ctypes.c_int, ctypes.c_int]
        lib.navox_input_create.restype = ctypes.c_void_p
        lib.navox_input_destroy.argtypes = [ctypes.c_void_p]
        lib.navox_input_destroy.restype = None
        lib.navox_input_set_screen_size.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
        lib.navox_input_set_screen_size.restype = None
        lib.navox_input_move.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int]
        lib.navox_input_move.restype = ctypes.c_int
        lib.navox_input_click.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
        ]
        lib.navox_input_click.restype = ctypes.c_int
        lib.navox_input_drag.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
        lib.navox_input_drag.restype = ctypes.c_int
        lib.navox_input_scroll.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
        lib.navox_input_scroll.restype = ctypes.c_int
        lib.navox_input_key_combo.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int), ctypes.c_int]
        lib.navox_input_key_combo.restype = ctypes.c_int
        lib.navox_input_type_ascii.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
        lib.navox_input_type_ascii.restype = ctypes.c_int
        lib.navox_input_get_pos.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int)]
        lib.navox_input_get_pos.restype = None

        # Stage 1: Native libevdev, AT-SPI caret & Wayland clipboard
        lib.navox_evdev_create.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_float]
        lib.navox_evdev_create.restype = ctypes.c_void_p
        lib.navox_evdev_destroy.argtypes = [ctypes.c_void_p]
        lib.navox_evdev_destroy.restype = None
        lib.navox_atspi_find_caret.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int)]
        lib.navox_atspi_find_caret.restype = ctypes.c_int
        lib.navox_clipboard_set.argtypes = [ctypes.c_char_p]
        lib.navox_clipboard_set.restype = ctypes.c_int
        lib.navox_clipboard_get.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)]
        lib.navox_clipboard_get.restype = ctypes.c_int

        # Stage 2: Native Silero VAD + Sherpa-ONNX Wake Engine
        lib.navox_wake_create.argtypes = [
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_int,
        ]
        lib.navox_wake_create.restype = ctypes.c_void_p
        lib.navox_wake_destroy.argtypes = [ctypes.c_void_p]
        lib.navox_wake_destroy.restype = None
        lib.navox_wake_reset.argtypes = [ctypes.c_void_p]
        lib.navox_wake_reset.restype = None
        lib.navox_wake_process_pcm16.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        lib.navox_wake_process_pcm16.restype = ctypes.c_int

        # Stage 3: Native C++ QPainter ARGB32 Aura & Orb renderers
        lib.navox_render_aura_argb32.argtypes = [
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_float,
            ctypes.c_float,
            ctypes.c_float,
            ctypes.c_int,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_int,
        ]
        lib.navox_render_aura_argb32.restype = ctypes.c_int
        lib.navox_render_orb_argb32.argtypes = [
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_float,
            ctypes.c_float,
            ctypes.c_int,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_int,
        ]
        lib.navox_render_orb_argb32.restype = ctypes.c_int
        lib.navox_render_gate_card_argb32.argtypes = [
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_float,
            ctypes.c_uint32,
            ctypes.c_float,
            ctypes.c_void_p,
            ctypes.c_int,
        ]
        lib.navox_render_gate_card_argb32.restype = ctypes.c_int

        # Stage 4: Native C++ Desktop App Scanner & SQLite Document Search
        lib.navox_scan_desktop_apps_json.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
        lib.navox_scan_desktop_apps_json.restype = ctypes.c_int
        lib.navox_search_docs_sqlite_json.argtypes = [
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        lib.navox_search_docs_sqlite_json.restype = ctypes.c_int

        # Stage 5: Native C++ Telemetry, Process List & Pruned File Finder
        lib.navox_get_telemetry_json.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
        lib.navox_get_telemetry_json.restype = ctypes.c_int
        lib.navox_list_processes_json.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)]
        lib.navox_list_processes_json.restype = ctypes.c_int
        lib.navox_find_files_json.argtypes = [
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        lib.navox_find_files_json.restype = ctypes.c_int

        _LIB = lib
        atexit.register(shutdown_native)
    except Exception:
        _LIB = None
    return _LIB


def native_available() -> bool:
    return _get_lib() is not None


def shutdown_native() -> None:
    if _LIB is not None:
        try:
            _LIB.navox_shutdown_native()
        except Exception:
            pass


def is_wayland_session() -> bool:
    try:
        from PySide6.QtGui import QGuiApplication

        return QGuiApplication.platformName().lower().startswith("wayland")
    except Exception:
        return False


def _qwindow_ptr(widget: Any) -> int | None:
    try:
        import shiboken6

        widget.winId()
        qwin = widget.windowHandle()
        if qwin is None:
            return None
        ptrs = shiboken6.getCppPointer(qwin)
        return int(ptrs[0]) if ptrs else None
    except Exception:
        return None


def set_layer_blur(
    widget: Any,
    enabled: bool = False,
    rect: tuple[int, int, int, int] | None = None,
    radius: int = 22,
) -> bool:
    if not is_wayland_session():
        return False
    lib = _get_lib()
    ptr = _qwindow_ptr(widget)
    if lib is None or not ptr:
        return False
    if rect is not None:
        rx, ry, rw, rh = rect
        return (
            lib.navox_ls_set_rounded_blur(
                ctypes.c_void_p(ptr),
                1 if enabled else 0,
                int(rx),
                int(ry),
                int(rw),
                int(rh),
                int(radius),
            )
            == 0
        )
    return lib.navox_ls_set_blur(ctypes.c_void_p(ptr), 1 if enabled else 0) == 0


def configure_layer_window(
    widget: Any,
    layer: int = LAYER_OVERLAY,
    anchors: int = ANCHOR_TOP | ANCHOR_LEFT,
    margins: tuple[int, int, int, int] = (0, 0, 0, 0),
    keyboard: int = KB_NONE,
    exclusive_zone: int = -1,
    scope: str = "navox",
    blur: bool = False,
) -> bool:
    """Attach KDE LayerShellQt native Wayland surface properties directly to a Qt widget."""
    if not is_wayland_session():
        return False
    lib = _get_lib()
    ptr = _qwindow_ptr(widget)
    if lib is None or not ptr:
        return False
    l_m, t_m, r_m, b_m = margins
    rc = lib.navox_ls_configure(
        ctypes.c_void_p(ptr),
        int(layer),
        int(anchors),
        int(l_m),
        int(t_m),
        int(r_m),
        int(b_m),
        int(keyboard),
        int(exclusive_zone),
        scope.encode("utf-8"),
    )
    lib.navox_ls_set_blur(ctypes.c_void_p(ptr), 1 if blur else 0)
    return rc == 0


def move_layer_window(widget: Any, left: int, top: int, right: int = 0, bottom: int = 0) -> bool:
    if not is_wayland_session():
        return False
    lib = _get_lib()
    ptr = _qwindow_ptr(widget)
    if lib is None or not ptr:
        return False
    return lib.navox_ls_set_margins(ctypes.c_void_p(ptr), int(left), int(top), int(right), int(bottom)) == 0


def set_layer_keyboard(widget: Any, keyboard: int) -> bool:
    if not is_wayland_session():
        return False
    lib = _get_lib()
    ptr = _qwindow_ptr(widget)
    if lib is None or not ptr:
        return False
    return lib.navox_ls_set_keyboard(ctypes.c_void_p(ptr), int(keyboard)) == 0


def set_layer_mask_frame(widget: Any, width: int, height: int, thickness: int) -> bool:
    if not is_wayland_session():
        return False
    lib = _get_lib()
    ptr = _qwindow_ptr(widget)
    if lib is None or not ptr:
        return False
    return lib.navox_ls_set_mask_frame(ctypes.c_void_p(ptr), int(width), int(height), int(thickness)) == 0


def capture_jpeg_native(
    max_width: int = 1440,
    show_grid: bool = True,
    region: list[int] | None = None,
    last_click: tuple[int, int] | None = None,
) -> tuple[bool, bytes, int, int]:
    lib = _get_lib()
    if lib is None:
        return False, b"", 0, 0
    reg_ptr = (ctypes.c_int * 4)(*[int(v) for v in region[:4]]) if region and len(region) == 4 else None
    clk_ptr = (ctypes.c_int * 2)(int(last_click[0]), int(last_click[1])) if last_click else None
    buf = ctypes.POINTER(ctypes.c_uint8)()
    blen = ctypes.c_int(0)
    nw = ctypes.c_int(0)
    nh = ctypes.c_int(0)
    rc = lib.navox_capture_jpeg(
        int(max_width),
        1 if show_grid else 0,
        reg_ptr,
        clk_ptr,
        ctypes.byref(buf),
        ctypes.byref(blen),
        ctypes.byref(nw),
        ctypes.byref(nh),
    )
    if rc != 0 or not buf or blen.value <= 0:
        if buf:
            lib.navox_free_buf(buf)
        return False, b"", 0, 0
    try:
        data = ctypes.string_at(buf, blen.value)
        return True, data, int(nw.value), int(nh.value)
    finally:
        lib.navox_free_buf(buf)


def capture_luma_thumb_native(thumb_w: int = 32, thumb_h: int = 18) -> list[int] | None:
    lib = _get_lib()
    if lib is None:
        return None
    arr = (ctypes.c_uint8 * (thumb_w * thumb_h))()
    rc = lib.navox_capture_luma_thumb(int(thumb_w), int(thumb_h), arr)
    if rc != 0:
        return None
    return list(arr)


def find_text_ocr_native(query: str, region: list[int] | None = None) -> dict[str, Any] | None:
    lib = _get_lib()
    if lib is None:
        return None
    reg_ptr = (ctypes.c_int * 4)(*[int(v) for v in region[:4]]) if region and len(region) == 4 else None
    jptr = ctypes.c_void_p()
    rc = lib.navox_find_text_ocr_json(query.encode("utf-8"), reg_ptr, ctypes.byref(jptr))
    if rc != 0 or not jptr.value:
        if jptr.value:
            lib.navox_free_buf(jptr)
        return None
    try:
        raw = ctypes.cast(jptr, ctypes.c_char_p).value.decode("utf-8")
        return json.loads(raw)
    except Exception:
        return None
    finally:
        lib.navox_free_buf(jptr)


def compute_spectrum24_native(pcm16_bytes: bytes) -> tuple[list[float], float] | None:
    lib = _get_lib()
    if lib is None or not pcm16_bytes:
        return None
    n_samples = len(pcm16_bytes) // 2
    if n_samples <= 0:
        return [0.0] * 24, 0.0
    in_buf = (ctypes.c_int16 * n_samples).from_buffer_copy(pcm16_bytes[: n_samples * 2])
    spec = (ctypes.c_float * 24)()
    rms = ctypes.c_float(0.0)
    lib.navox_compute_spectrum24(in_buf, n_samples, spec, ctypes.byref(rms))
    return [float(spec[i]) for i in range(24)], float(rms.value)


class NativeVoiceDsp:
    """C++ WebRTC AEC3 + NoiseSuppression + AGC2 + 24-band Spectrum wrapper."""

    def __init__(self, sample_rate: int = 16000, enabled: bool = True) -> None:
        self._lib = _get_lib()
        self._handle: ctypes.c_void_p | None = None
        if self._lib is not None:
            ptr = self._lib.navox_dsp_create(int(sample_rate))
            if ptr:
                self._handle = ctypes.c_void_p(ptr)
                # Keep unaligned in-app AEC off so hardware playout skew never distorts speech;
                # speaker echo suppression is handled cleanly by calibrated playback gating.
                self._lib.navox_dsp_set_enabled(self._handle, 1 if enabled else 0, 0, 0)

    @property
    def active(self) -> bool:
        return self._handle is not None and self._lib is not None

    def set_enabled(self, enabled: bool, aec_enabled: bool = False, rnnoise_enabled: bool = False) -> None:
        if self.active:
            assert self._lib is not None
            self._lib.navox_dsp_set_enabled(
                self._handle,
                1 if enabled else 0,
                1 if aec_enabled else 0,
                1 if rnnoise_enabled else 0,
            )

    def feed_far_pcm24k(self, pcm24k_bytes: bytes) -> None:
        if not self.active or not pcm24k_bytes:
            return
        n = len(pcm24k_bytes) // 2
        if n <= 0:
            return
        buf = (ctypes.c_int16 * n).from_buffer_copy(pcm24k_bytes[: n * 2])
        assert self._lib is not None
        self._lib.navox_dsp_feed_far_pcm24k(self._handle, buf, n)

    def clear_far(self) -> None:
        if self.active:
            assert self._lib is not None
            self._lib.navox_dsp_clear_far(self._handle)

    def process_near_pcm16k(self, pcm16k_bytes: bytes) -> tuple[bytes, float, list[float], bool] | None:
        if not self.active or not pcm16k_bytes:
            return None
        n = len(pcm16k_bytes) // 2
        if n <= 0:
            return pcm16k_bytes, 0.0, [0.0] * 24, False
        in_buf = (ctypes.c_int16 * n).from_buffer_copy(pcm16k_bytes[: n * 2])
        out_buf = (ctypes.c_int16 * n)()
        rms = ctypes.c_float(0.0)
        spec = (ctypes.c_float * 24)()
        vd = ctypes.c_int(0)
        assert self._lib is not None
        rc = self._lib.navox_dsp_process_near_pcm16k(
            self._handle,
            in_buf,
            n,
            out_buf,
            ctypes.byref(rms),
            spec,
            ctypes.byref(vd),
        )
        if rc != 0:
            return None
        return bytes(out_buf), float(rms.value), [float(spec[i]) for i in range(24)], bool(vd.value)

    def close(self) -> None:
        if self._handle is not None and self._lib is not None:
            self._lib.navox_dsp_destroy(self._handle)
        self._handle = None


class NativeAudioStream:
    """Direct PipeWire/PulseAudio C stream via libpulse-simple (zero parecord/paplay subprocesses)."""

    def __init__(self, handle: int) -> None:
        self._lib = _get_lib()
        self._handle = ctypes.c_void_p(handle) if handle else None

    @classmethod
    def open_capture(cls, device: str = "", sample_rate: int = 16000, channels: int = 1, latency_msec: int = 40) -> "NativeAudioStream | None":
        lib = _get_lib()
        if lib is None:
            return None
        dev_b = device.encode("utf-8") if device else b""
        ptr = lib.navox_audio_open_capture(dev_b, int(sample_rate), int(channels), int(latency_msec))
        return cls(ptr) if ptr else None

    @classmethod
    def open_playback(cls, device: str = "", sample_rate: int = 24000, channels: int = 1, latency_msec: int = 45) -> "NativeAudioStream | None":
        lib = _get_lib()
        if lib is None:
            return None
        dev_b = device.encode("utf-8") if device else b""
        ptr = lib.navox_audio_open_playback(dev_b, int(sample_rate), int(channels), int(latency_msec))
        return cls(ptr) if ptr else None

    def read(self, nbytes: int) -> bytes:
        if not self._handle or not self._lib:
            return b""
        buf = (ctypes.c_uint8 * nbytes)()
        got = self._lib.navox_audio_read(self._handle, buf, int(nbytes))
        return bytes(buf[:got]) if got > 0 else b""

    def write(self, data: bytes) -> bool:
        if not self._handle or not self._lib or not data:
            return False
        buf = (ctypes.c_uint8 * len(data)).from_buffer_copy(data)
        return self._lib.navox_audio_write(self._handle, buf, len(data)) >= 0

    def drain(self) -> None:
        if self._handle and self._lib:
            self._lib.navox_audio_drain(self._handle)

    def close(self) -> None:
        if self._handle and self._lib:
            self._lib.navox_audio_close(self._handle)
        self._handle = None


class NativeInputEngine:
    """Compiled C++ /dev/uinput mouse & keyboard driver."""

    def __init__(self, width: int = 1920, height: int = 1080) -> None:
        self._lib = _get_lib()
        self._handle: ctypes.c_void_p | None = None
        if self._lib is not None:
            ptr = self._lib.navox_input_create(int(width), int(height))
            if ptr:
                self._handle = ctypes.c_void_p(ptr)

    @property
    def active(self) -> bool:
        return self._handle is not None and self._lib is not None

    def set_screen_size(self, width: int, height: int) -> None:
        if self.active:
            assert self._lib is not None
            self._lib.navox_input_set_screen_size(self._handle, int(width), int(height))

    def move(self, x: int, y: int, human_like: bool = True) -> bool:
        if not self.active:
            return False
        assert self._lib is not None
        return self._lib.navox_input_move(self._handle, int(x), int(y), 1 if human_like else 0) == 0

    def click(self, btn_code: int, x: int, y: int, double_click: bool = False, move_first: bool = True) -> bool:
        if not self.active:
            return False
        assert self._lib is not None
        return (
            self._lib.navox_input_click(
                self._handle,
                int(btn_code),
                int(x),
                int(y),
                1 if double_click else 0,
                1 if move_first else 0,
            )
            == 0
        )

    def drag(self, sx: int, sy: int, ex: int, ey: int) -> bool:
        if not self.active:
            return False
        assert self._lib is not None
        return self._lib.navox_input_drag(self._handle, int(sx), int(sy), int(ex), int(ey)) == 0

    def scroll(self, delta: int, steps: int = 3) -> bool:
        if not self.active:
            return False
        assert self._lib is not None
        return self._lib.navox_input_scroll(self._handle, int(delta), int(steps)) == 0

    def key_combo(self, codes: list[int]) -> bool:
        if not self.active or not codes:
            return False
        arr = (ctypes.c_int * len(codes))(*[int(c) for c in codes])
        assert self._lib is not None
        return self._lib.navox_input_key_combo(self._handle, arr, len(codes)) == 0

    def type_ascii(self, text: str, press_enter: bool = False) -> bool:
        if not self.active:
            return False
        assert self._lib is not None
        return self._lib.navox_input_type_ascii(self._handle, text.encode("ascii"), 1 if press_enter else 0) == 0

    def get_pos(self) -> tuple[int, int]:
        if not self.active:
            return 960, 540
        x = ctypes.c_int(0)
        y = ctypes.c_int(0)
        assert self._lib is not None
        self._lib.navox_input_get_pos(self._handle, ctypes.byref(x), ctypes.byref(y))
        return int(x.value), int(y.value)

    def close(self) -> None:
        if self._handle is not None and self._lib is not None:
            self._lib.navox_input_destroy(self._handle)
        self._handle = None


EVDEV_TRIGGER = 1
EVDEV_ESCAPE = 2
EVDEV_MOUSE_PRESS = 3
EVDEV_MOUSE_RELEASE = 4
EVDEV_ANY_KEY = 5
EVDEV_TYPE_TO_SIRI = 6
EVDEV_SELECTION_KEY = 7
EVDEV_TYPING_KEY = 8
EVDEV_COMPOSE_HOTKEY = 9

_EVDEV_CB_TYPE = ctypes.CFUNCTYPE(None, ctypes.c_int, ctypes.c_int, ctypes.c_void_p)


class NativeEvdevWatcher:
    """Zero-GIL C++ libevdev global hotkey, mouse & typing watcher."""

    def __init__(self, on_event: Any, debounce_sec: float = 0.45) -> None:
        self._lib = _get_lib()
        self._handle: ctypes.c_void_p | None = None
        self._on_event = on_event
        self._debounce = float(debounce_sec)
        self._cb_ref: Any = None

    def start(self) -> bool:
        if self._handle is not None:
            return True
        if self._lib is None:
            return False

        def _trampoline(kind: int, key_code: int, _ud: Any) -> None:
            try:
                self._on_event(int(kind), int(key_code))
            except Exception:
                pass

        self._cb_ref = _EVDEV_CB_TYPE(_trampoline)
        ptr = self._lib.navox_evdev_create(self._cb_ref, None, ctypes.c_float(self._debounce))
        if ptr:
            self._handle = ctypes.c_void_p(ptr)
            return True
        self._cb_ref = None
        return False

    def stop(self) -> None:
        if self._handle is not None and self._lib is not None:
            self._lib.navox_evdev_destroy(self._handle)
        self._handle = None
        self._cb_ref = None


def find_atspi_caret_native(active_win_cls: str = "") -> tuple[int, int] | None:
    lib = _get_lib()
    if lib is None:
        return None
    x = ctypes.c_int(0)
    y = ctypes.c_int(0)
    rc = lib.navox_atspi_find_caret((active_win_cls or "").encode("utf-8"), ctypes.byref(x), ctypes.byref(y))
    if rc == 0:
        return int(x.value), int(y.value)
    return None


def clipboard_set_native(text: str) -> bool:
    lib = _get_lib()
    if lib is None or not text:
        return False
    return lib.navox_clipboard_set(text.encode("utf-8")) == 0


def clipboard_get_native(primary: bool = False) -> str | None:
    lib = _get_lib()
    if lib is None:
        return None
    out_ptr = ctypes.c_void_p()
    rc = lib.navox_clipboard_get(1 if primary else 0, ctypes.byref(out_ptr))
    if rc != 0:
        return None
    if not out_ptr.value:
        return ""
    try:
        return ctypes.cast(out_ptr.value, ctypes.c_char_p).value.decode("utf-8", errors="replace")
    finally:
        lib.navox_free_buf(out_ptr.value)


class NativeWakeEngine:
    """C++ Silero VAD + Sherpa-ONNX KWS + ASR fallback wake engine."""

    def __init__(
        self,
        sherpa_capi_so: str,
        silero_vad_onnx: str,
        kws_dir: str,
        keywords_file: str,
        sample_rate: int = 16000,
    ) -> None:
        self._lib = _get_lib()
        self._handle: ctypes.c_void_p | None = None
        if self._lib is not None:
            ptr = self._lib.navox_wake_create(
                sherpa_capi_so.encode("utf-8"),
                silero_vad_onnx.encode("utf-8"),
                kws_dir.encode("utf-8"),
                keywords_file.encode("utf-8"),
                int(sample_rate),
            )
            if ptr:
                self._handle = ctypes.c_void_p(ptr)

    @property
    def active(self) -> bool:
        return self._handle is not None and self._lib is not None

    def reset(self) -> None:
        if self.active:
            assert self._lib is not None
            self._lib.navox_wake_reset(self._handle)

    def process_pcm16(self, pcm16_bytes: bytes) -> tuple[bool, bytes, str, str]:
        """Returns (speech_ended, segment_pcm16, keyword_hit, asr_text)."""
        if not self.active or not pcm16_bytes:
            return False, b"", "", ""
        n = len(pcm16_bytes) // 2
        if n <= 0:
            return False, b"", "", ""
        in_buf = (ctypes.c_int16 * n).from_buffer_copy(pcm16_bytes[: n * 2])
        speech_ended = ctypes.c_int(0)
        seg_ptr = ctypes.c_void_p()
        seg_n = ctypes.c_int(0)
        kw_ptr = ctypes.c_void_p()
        asr_ptr = ctypes.c_void_p()
        assert self._lib is not None
        self._lib.navox_wake_process_pcm16(
            self._handle,
            in_buf,
            n,
            ctypes.byref(speech_ended),
            ctypes.byref(seg_ptr),
            ctypes.byref(seg_n),
            ctypes.byref(kw_ptr),
            ctypes.byref(asr_ptr),
        )
        seg_bytes = b""
        kw = ""
        asr = ""
        try:
            if seg_ptr.value and seg_n.value > 0:
                seg_bytes = ctypes.string_at(seg_ptr.value, int(seg_n.value) * 2)
            if kw_ptr.value:
                kw = ctypes.cast(kw_ptr.value, ctypes.c_char_p).value.decode("utf-8", errors="replace")
            if asr_ptr.value:
                asr = ctypes.cast(asr_ptr.value, ctypes.c_char_p).value.decode("utf-8", errors="replace")
        finally:
            if seg_ptr.value:
                self._lib.navox_free_buf(seg_ptr.value)
            if kw_ptr.value:
                self._lib.navox_free_buf(kw_ptr.value)
            if asr_ptr.value:
                self._lib.navox_free_buf(asr_ptr.value)
        return bool(speech_ended.value), seg_bytes, kw, asr

    def close(self) -> None:
        if self._handle is not None and self._lib is not None:
            self._lib.navox_wake_destroy(self._handle)
        self._handle = None


def render_aura_native(
    width: int,
    height: int,
    thickness: int,
    phase: float,
    amp: float,
    vis: float,
    state_code: int,
    c1_rgb: int,
    c2_rgb: int,
    c3_rgb: int,
    buf_ptr: int,
    stride: int,
) -> bool:
    lib = _get_lib()
    if lib is None or not buf_ptr:
        return False
    return (
        lib.navox_render_aura_argb32(
            int(width),
            int(height),
            int(thickness),
            ctypes.c_float(phase),
            ctypes.c_float(amp),
            ctypes.c_float(vis),
            int(state_code),
            ctypes.c_uint32(c1_rgb),
            ctypes.c_uint32(c2_rgb),
            ctypes.c_uint32(c3_rgb),
            ctypes.c_void_p(buf_ptr),
            int(stride),
        )
        == 0
    )


def render_orb_native(
    width: int,
    height: int,
    phase: float,
    amp: float,
    thinking: bool,
    c1_rgb: int,
    c2_rgb: int,
    c3_rgb: int,
    buf_ptr: int,
    stride: int,
) -> bool:
    lib = _get_lib()
    if lib is None or not buf_ptr:
        return False
    return (
        lib.navox_render_orb_argb32(
            int(width),
            int(height),
            ctypes.c_float(phase),
            ctypes.c_float(amp),
            1 if thinking else 0,
            ctypes.c_uint32(c1_rgb),
            ctypes.c_uint32(c2_rgb),
            ctypes.c_uint32(c3_rgb),
            ctypes.c_void_p(buf_ptr),
            int(stride),
        )
        == 0
    )


def render_gate_card_native(
    width: int,
    height: int,
    phase: float,
    flash_rgb: int,
    flash_alpha: float,
    buf_ptr: int,
    stride: int,
) -> bool:
    lib = _get_lib()
    if lib is None or not buf_ptr:
        return False
    return (
        lib.navox_render_gate_card_argb32(
            int(width),
            int(height),
            ctypes.c_float(phase),
            ctypes.c_uint32(flash_rgb),
            ctypes.c_float(flash_alpha),
            ctypes.c_void_p(buf_ptr),
            int(stride),
        )
        == 0
    )


def _decode_owned_json(lib: ctypes.CDLL, out_ptr: ctypes.c_void_p, expected_type: type) -> Any | None:
    if not out_ptr.value:
        return None
    try:
        raw = ctypes.cast(out_ptr.value, ctypes.c_char_p).value.decode("utf-8", errors="replace")
        data = json.loads(raw)
        return data if isinstance(data, expected_type) else None
    except Exception:
        return None
    finally:
        lib.navox_free_buf(out_ptr.value)


def scan_desktop_apps_native() -> list[dict[str, Any]] | None:
    lib = _get_lib()
    if lib is None:
        return None
    out_ptr = ctypes.c_void_p()
    rc = lib.navox_scan_desktop_apps_json(ctypes.byref(out_ptr))
    return _decode_owned_json(lib, out_ptr, list) if rc == 0 else None


def search_docs_sqlite_native(db_path: str, query: str, limit: int = 4) -> list[dict[str, str]] | None:
    lib = _get_lib()
    if lib is None or not db_path or not query:
        return None
    out_ptr = ctypes.c_void_p()
    rc = lib.navox_search_docs_sqlite_json(
        db_path.encode("utf-8"),
        query.encode("utf-8"),
        int(limit),
        ctypes.byref(out_ptr),
    )
    return _decode_owned_json(lib, out_ptr, list) if rc == 0 else None


def get_telemetry_native() -> dict[str, Any] | None:
    lib = _get_lib()
    if lib is None:
        return None
    out_ptr = ctypes.c_void_p()
    rc = lib.navox_get_telemetry_json(ctypes.byref(out_ptr))
    return _decode_owned_json(lib, out_ptr, dict) if rc == 0 else None


def list_processes_native(limit: int = 30) -> list[dict[str, Any]] | None:
    lib = _get_lib()
    if lib is None:
        return None
    out_ptr = ctypes.c_void_p()
    rc = lib.navox_list_processes_json(int(limit), ctypes.byref(out_ptr))
    return _decode_owned_json(lib, out_ptr, list) if rc == 0 else None


def find_files_native(
    root_dir: str,
    query: str,
    max_results: int = 25,
    max_depth: int = 6,
) -> list[dict[str, str]] | None:
    lib = _get_lib()
    if lib is None or not root_dir or not query:
        return None
    out_ptr = ctypes.c_void_p()
    rc = lib.navox_find_files_json(
        root_dir.encode("utf-8"),
        query.encode("utf-8"),
        int(max_results),
        int(max_depth),
        ctypes.byref(out_ptr),
    )
    return _decode_owned_json(lib, out_ptr, list) if rc == 0 else None
