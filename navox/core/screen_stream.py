"""Smart live screen streaming with instant initial frame + numpy change-detection."""

from __future__ import annotations

import io
import threading
import time
from typing import Callable

import numpy as np
from PIL import Image

from navox.tools.vision_tools import VisionTools


class LiveScreenStreamer:
    """Streams live changed screen frames to Gemini Live when Live Vision is enabled."""

    def __init__(
        self,
        vision: VisionTools,
        on_frame: Callable[[bytes], None],
        on_status: Callable[[bool], None] | None = None,
        interval_sec: float = 1.6,
        diff_threshold: float = 0.012,
    ) -> None:
        self.vision = vision
        self.on_frame = on_frame
        self.on_status = on_status
        self.interval_sec = max(1.0, float(interval_sec))
        self.diff_threshold = diff_threshold

        self._enabled = False
        self._stop = False
        self._thread: threading.Thread | None = None
        self._prev_thumb: np.ndarray | None = None
        self._last_sent_ts = 0.0
        self.frames_sent = 0

    @property
    def is_enabled(self) -> bool:
        return self._enabled

    def set_enabled(self, enabled: bool) -> None:
        if self._enabled == enabled:
            return
        self._enabled = enabled
        self._prev_thumb = None
        self._last_sent_ts = 0.0
        if enabled:
            self._start_worker()
        if self.on_status:
            self.on_status(enabled)

    def stop(self) -> None:
        self._stop = True
        self._enabled = False

    def _start_worker(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop = False
        self._thread = threading.Thread(target=self._loop, daemon=True, name="navox-live-vision")
        self._thread.start()

    @staticmethod
    def _thumb_array(jpeg_bytes: bytes) -> np.ndarray:
        with Image.open(io.BytesIO(jpeg_bytes)) as img:
            gray = img.convert("L").resize((64, 36), Image.Resampling.BILINEAR)
            return np.asarray(gray, dtype=np.float32) / 255.0

    def _loop(self) -> None:
        while not self._stop:
            if not self._enabled:
                time.sleep(0.20)
                continue

            res = self.vision.capture_screen(max_width=1024, show_grid=False)
            img_bytes = res.get("_image_bytes")
            if res.get("ok") and img_bytes:
                thumb = self._thumb_array(img_bytes)
                now = time.monotonic()
                changed = (
                    self._prev_thumb is None
                    or float(np.mean(np.abs(thumb - self._prev_thumb))) >= self.diff_threshold
                    or (now - self._last_sent_ts) >= 10.0
                )
                if changed:
                    self._prev_thumb = thumb
                    self._last_sent_ts = now
                    self.frames_sent += 1
                    self.on_frame(img_bytes)

            time.sleep(self.interval_sec)
