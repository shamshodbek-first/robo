"""Pro-grade audio I/O with PipeWire USB hot-plug auto-switching, Voice Clarity DSP, and 24-band spectrum."""

from __future__ import annotations

import queue
import shutil
import subprocess
import threading
import time
from typing import Callable

import numpy as np

from navox.core.native_bridge import (
    NativeAudioStream,
    NativeVoiceDsp,
    compute_spectrum24_native,
    native_available,
)

INPUT_SAMPLE_RATE = 16000
OUTPUT_SAMPLE_RATE = 24000
CHANNELS = 1
INPUT_CHUNK_SAMPLES = 640  # 40ms @ 16kHz -> 1280 bytes
INPUT_CHUNK_BYTES = INPUT_CHUNK_SAMPLES * 2
SPECTRUM_BARS = 24


def list_audio_sources() -> list[str]:
    """Return available non-monitor PipeWire/PulseAudio input source names."""
    if not shutil.which("pactl"):
        return []
    try:
        proc = subprocess.run(
            ["pactl", "list", "short", "sources"],
            capture_output=True,
            text=True,
            timeout=2.5,
        )
        if proc.returncode != 0:
            return []
        sources: list[str] = []
        for line in proc.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) < 2:
                continue
            name = parts[1].strip()
            if name and not name.endswith(".monitor"):
                sources.append(name)
        return sources
    except Exception:
        return []


def get_default_source() -> str:
    if not shutil.which("pactl"):
        return ""
    try:
        proc = subprocess.run(
            ["pactl", "get-default-source"],
            capture_output=True,
            text=True,
            timeout=2.0,
        )
        return proc.stdout.strip() if proc.returncode == 0 else ""
    except Exception:
        return ""


def ensure_webrtc_denoised_source(source_name: str = "navox_clean_mic") -> bool:
    """Load PipeWire's WebRTC noise-suppression + echo-cancel virtual mic if available."""
    if not shutil.which("pactl"):
        return False
    existing = list_audio_sources()
    if any(source_name in s or "echo-cancel" in s.lower() for s in existing):
        return True
    try:
        proc = subprocess.run(
            [
                "pactl",
                "load-module",
                "module-echo-cancel",
                "aec_method=webrtc",
                f"source_name={source_name}",
                "aec_args=noise_suppression=true analog_gain_control=false digital_gain_control=true voice_detection=true",
            ],
            capture_output=True,
            text=True,
            timeout=3,
        )
        return proc.returncode == 0
    except Exception:
        return False


def select_preferred_source(
    configured_device: str,
    sources: list[str],
    default_source: str = "",
) -> str:
    """Choose best microphone: explicit config > USB mic > Bluetooth mic > WebRTC denoised > default."""
    if not sources:
        return default_source

    pref = (configured_device or "auto").strip()
    if pref and pref != "auto" and pref in sources:
        return pref

    usb_sources = [s for s in sources if "usb" in s.lower()]
    if usb_sources:
        return usb_sources[0]

    bt_sources = [s for s in sources if "bluez" in s.lower()]
    if bt_sources:
        return bt_sources[0]

    clean_sources = [s for s in sources if "navox_clean" in s.lower() or "echo-cancel" in s.lower()]
    if clean_sources:
        return clean_sources[0]

    if default_source and default_source in sources:
        return default_source

    return sources[0]


def friendly_source_name(source_name: str) -> str:
    low = source_name.lower()
    if not source_name:
        return "Default Mic"
    if "usb" in low:
        return "USB Mic"
    if "bluez" in low:
        return "Bluetooth Mic"
    if "navox_clean" in low or "echo-cancel" in low:
        return "Built-in Mic (Denoised)"
    if "pci" in low:
        return "Built-in Mic"
    return source_name


def compute_rms(pcm16_bytes: bytes) -> float:
    """Compute normalized RMS amplitude (0.0 .. 1.0) from signed 16-bit PCM bytes."""
    if not pcm16_bytes:
        return 0.0
    arr = np.frombuffer(pcm16_bytes, dtype=np.int16)
    if arr.size == 0:
        return 0.0
    rms = float(np.sqrt(np.mean(arr.astype(np.float32) ** 2)) / 32768.0)
    return min(1.0, rms)


def compute_spectrum(pcm16_bytes: bytes, bars: int = SPECTRUM_BARS) -> list[float]:
    """Compute log-spaced normalized FFT energy bars (0.0 .. 1.0) for Siri equalizer visualization."""
    if not pcm16_bytes or len(pcm16_bytes) < 64:
        return [0.0] * bars
    if bars == SPECTRUM_BARS:
        native_res = compute_spectrum24_native(pcm16_bytes)
        if native_res is not None:
            return native_res[0]
    arr = np.frombuffer(pcm16_bytes, dtype=np.int16).astype(np.float32) / 32768.0
    window = np.hanning(arr.size)
    mag = np.abs(np.fft.rfft(arr * window))
    if mag.size <= bars:
        return [0.0] * bars
    useful = mag[1 : max(bars + 1, int(mag.size * 0.72))]
    splits = np.array_split(useful, bars)
    out: list[float] = []
    for band in splits:
        val = float(np.mean(band)) if band.size else 0.0
        scaled = min(1.0, (val ** 0.55) * 0.85)
        out.append(scaled)
    return out


def synthesize_chime(freq_a: float = 587.33, freq_b: float = 880.0, duration_ms: int = 160) -> bytes:
    """Synthesize a silky macOS Siri-style glass wake or sleep chime (24kHz PCM16)."""
    if freq_b > freq_a:
        # macOS Siri-inspired ascending luminous chord bloom (F5 + C6 shimmer)
        notes = [(0.0, 698.46, 0.16, 0.13), (0.075, 1046.50, 0.22, 0.14), (0.075, 1567.98, 0.20, 0.05)]
        total_sec = 0.31
    else:
        # Gentle macOS descending soft glass exhale (C6 -> G5)
        notes = [(0.0, 1046.50, 0.15, 0.10), (0.07, 698.46, 0.20, 0.11)]
        total_sec = 0.28

    total_samples = int(OUTPUT_SAMPLE_RATE * total_sec)
    buf = np.zeros(total_samples, dtype=np.float32)
    for start_s, freq, dur_s, amp in notes:
        i0 = int(start_s * OUTPUT_SAMPLE_RATE)
        n = min(total_samples - i0, int(dur_s * OUTPUT_SAMPLE_RATE))
        if n <= 0:
            continue
        t = np.linspace(0.0, dur_s, n, endpoint=False)
        attack = np.minimum(1.0, t / 0.014)
        decay = np.exp(-t * (5.2 / max(0.08, dur_s)))
        env = attack * decay
        tone = 0.78 * np.sin(2.0 * np.pi * freq * t) + 0.22 * np.sin(4.0 * np.pi * freq * t)
        buf[i0 : i0 + n] += (amp * env * tone).astype(np.float32)

    pcm = (np.clip(buf, -0.95, 0.95) * 32767.0).astype(np.int16)
    return pcm.tobytes()


def synthesize_timer_bell() -> bytes:
    """Synthesize a crisp macOS Clock / Radar crystal bell arpeggio (24kHz PCM16)."""
    notes = [
        (0.00, 1046.50, 0.26, 0.16),
        (0.11, 1318.51, 0.26, 0.16),
        (0.22, 1567.98, 0.30, 0.17),
        (0.34, 2093.00, 0.45, 0.18),
    ]
    total_sec = 0.85
    total_samples = int(OUTPUT_SAMPLE_RATE * total_sec)
    buf = np.zeros(total_samples, dtype=np.float32)
    for start_s, freq, dur_s, amp in notes:
        i0 = int(start_s * OUTPUT_SAMPLE_RATE)
        n = min(total_samples - i0, int(dur_s * OUTPUT_SAMPLE_RATE))
        if n <= 0:
            continue
        t = np.linspace(0.0, dur_s, n, endpoint=False)
        attack = np.minimum(1.0, t / 0.008)
        decay = np.exp(-t * 6.5)
        bell = (
            0.72 * np.sin(2.0 * np.pi * freq * t)
            + 0.20 * np.sin(2.0 * np.pi * (freq * 2.0) * t)
            + 0.08 * np.sin(2.0 * np.pi * (freq * 3.0) * t)
        )
        buf[i0 : i0 + n] += (amp * attack * decay * bell).astype(np.float32)

    pcm = (np.clip(buf, -0.95, 0.95) * 32767.0).astype(np.int16)
    return pcm.tobytes()


class VoiceClarityFilter:
    """Studio-clean real-time voice conditioning using native WebRTC AEC3/NS/AGC2 (with SciPy fallback)."""

    def __init__(self, sample_rate: int = INPUT_SAMPLE_RATE, enabled: bool = True) -> None:
        self.sample_rate = sample_rate
        self.enabled = enabled
        self._noise_floor = 0.005
        self._noise_spec: np.ndarray | None = None
        self._gain = 1.25
        self._speech_hang = 0
        self._sos = None
        self._zi = None
        self._last_spectrum: list[float] = [0.0] * SPECTRUM_BARS
        self._native_dsp = NativeVoiceDsp(sample_rate=sample_rate, enabled=enabled)
        if not self._native_dsp.active:
            self._init_filter()

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = bool(enabled)
        self._native_dsp.set_enabled(self.enabled, aec_enabled=False, rnnoise_enabled=False)

    def feed_far_pcm24k(self, pcm24k_bytes: bytes) -> None:
        self._native_dsp.feed_far_pcm24k(pcm24k_bytes)

    def clear_far(self) -> None:
        self._native_dsp.clear_far()

    def close(self) -> None:
        self._native_dsp.close()

    def _init_filter(self) -> None:
        try:
            from scipy.signal import butter, sosfilt_zi  # type: ignore

            nyq = self.sample_rate / 2.0
            low = 85.0 / nyq
            high = min(7400.0 / nyq, 0.94)
            self._sos = butter(4, [low, high], btype="bandpass", output="sos")
            self._zi = sosfilt_zi(self._sos) * 0.0
        except Exception:
            self._sos = None
            self._zi = None

    def process(self, pcm16_bytes: bytes) -> tuple[bytes, float]:
        """Condition voice cleanly without chopping syllables or adding rectangular-FFT artifacts."""
        if not pcm16_bytes:
            return pcm16_bytes, 0.0
        if self._native_dsp.active and self.enabled:
            native_out = self._native_dsp.process_near_pcm16k(pcm16_bytes)
            if native_out is not None:
                clean_pcm, out_rms, spec24, _vd = native_out
                self._last_spectrum = spec24
                return clean_pcm, out_rms
        samples = np.frombuffer(pcm16_bytes, dtype=np.int16).astype(np.float32) / 32768.0
        if samples.size == 0:
            return pcm16_bytes, 0.0

        if not self.enabled:
            rms = min(1.0, float(np.sqrt(np.mean(samples**2))))
            return pcm16_bytes, rms

        if self._sos is not None and self._zi is not None:
            try:
                from scipy.signal import sosfilt  # type: ignore

                samples, self._zi = sosfilt(self._sos, samples, zi=self._zi)
            except Exception:
                samples = samples - np.mean(samples)
        else:
            samples = samples - np.mean(samples)

        frame_rms = float(np.sqrt(np.mean(samples**2)))
        if frame_rms < self._noise_floor * 2.0:
            self._noise_floor = 0.95 * self._noise_floor + 0.05 * max(0.0012, frame_rms)

        # Track stationary noise profile cleanly without destructive 40ms irfft synthesis
        if samples.size >= 128 and frame_rms < self._noise_floor * 2.2:
            mag = np.abs(np.fft.rfft(samples * np.hanning(samples.size)))
            if self._noise_spec is None or self._noise_spec.shape != mag.shape:
                self._noise_spec = mag.copy()
            else:
                self._noise_spec = 0.90 * self._noise_spec + 0.10 * mag

        # Hangover-protected linear speech conditioning (keep quiet background quiet so Gemini doesn't hallucinate)
        speech_thresh = max(0.007, self._noise_floor * 1.9)
        if frame_rms >= speech_thresh:
            self._speech_hang = 7
            desired_gain = min(2.2, max(1.0, 0.12 / max(frame_rms, 1e-4)))
            self._gain = 0.88 * self._gain + 0.12 * desired_gain
            samples = samples * self._gain
        elif self._speech_hang > 0:
            self._speech_hang -= 1
            samples = samples * min(self._gain, 1.8)
        else:
            attenuation = max(0.30, min(0.85, frame_rms / speech_thresh))
            samples = samples * attenuation

        # Transparent soft-knee limiter only on hot peaks (preserves linear speech waveform)
        peak = float(np.max(np.abs(samples)))
        if peak > 0.85:
            samples = np.where(
                np.abs(samples) > 0.85,
                np.sign(samples) * (0.85 + 0.12 * np.tanh((np.abs(samples) - 0.85) * 4.0)),
                samples,
            )

        out_rms = min(1.0, float(np.sqrt(np.mean(samples**2))))
        clean_pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()
        return clean_pcm, out_rms


class AudioEngine:
    """Bidirectional audio I/O preferring native PipeWire/PulseAudio with USB hot-plug switching."""

    def __init__(
        self,
        voice_clarity_dsp: bool = True,
        mic_device: str = "auto",
        on_mic_chunk: Callable[[bytes, float], None] | None = None,
        on_output_level: Callable[[float], None] | None = None,
        on_spectrum: Callable[[str, list[float]], None] | None = None,
        on_mic_device_changed: Callable[[str], None] | None = None,
        on_error: Callable[[str], None] | None = None,
        capture_enabled: bool = True,
    ) -> None:
        self.mic_device = mic_device or "auto"
        self.on_mic_chunk = on_mic_chunk
        self.on_output_level = on_output_level
        self.on_spectrum = on_spectrum
        self.on_mic_device_changed = on_mic_device_changed
        self.on_error = on_error
        self.dsp = VoiceClarityFilter(enabled=voice_clarity_dsp)

        self._running = False
        self._capture_enabled = bool(capture_enabled)
        self._mic_muted = False
        self._echo_guard = True
        self._is_playing = False
        self._last_output_ts = 0.0
        self._play_until_ts = 0.0

        self._current_source = ""
        self._restart_input_event = threading.Event()
        self._capture_event = threading.Event()
        if self._capture_enabled:
            self._capture_event.set()
        self._out_queue: queue.Queue[bytes | None] = queue.Queue(maxsize=450)
        self._in_thread: threading.Thread | None = None
        self._out_thread: threading.Thread | None = None
        self._watch_thread: threading.Thread | None = None
        self._in_proc: subprocess.Popen[bytes] | None = None
        self._out_proc: subprocess.Popen[bytes] | None = None
        self._in_stream: NativeAudioStream | None = None
        self._out_stream: NativeAudioStream | None = None
        self._out_abort = False
        self._backend = self._detect_backend()

    @staticmethod
    def _detect_backend() -> str:
        if native_available():
            return "native"
        # Prefer PulseAudio/PipeWire CLI streaming on Linux so USB & Bluetooth hot-plug works natively
        if shutil.which("parecord") and shutil.which("paplay"):
            return "pulse"
        if shutil.which("pw-cat"):
            return "pipewire"
        try:
            import sounddevice  # type: ignore  # noqa: F401

            return "sounddevice"
        except Exception:
            pass
        return "none"

    @property
    def backend_name(self) -> str:
        return self._backend

    @property
    def current_source_label(self) -> str:
        return friendly_source_name(self._current_source)

    @property
    def mic_muted(self) -> bool:
        return self._mic_muted

    def set_mic_muted(self, muted: bool) -> None:
        self._mic_muted = muted

    def set_echo_guard(self, enabled: bool) -> None:
        self._echo_guard = enabled

    def set_voice_clarity(self, enabled: bool) -> None:
        self.dsp.set_enabled(enabled)

    def set_capture_enabled(self, enabled: bool) -> None:
        """Start or stop hardware mic capture completely for 0% idle battery drain."""
        en = bool(enabled)
        if en == self._capture_enabled:
            return
        self._capture_enabled = en
        if en:
            self._capture_event.set()
        else:
            self._capture_event.clear()
            self.refresh_input_device()

    def set_mic_device(self, device: str) -> None:
        new_dev = (device or "auto").strip() or "auto"
        if new_dev != self.mic_device:
            self.mic_device = new_dev
            self.refresh_input_device()

    def refresh_input_device(self) -> None:
        self._restart_input_event.set()
        # Only terminate external subprocesses (never pa_simple_free across threads while reading!)
        proc = self._in_proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass

    @property
    def is_playing(self) -> bool:
        now = time.monotonic()
        return self._is_playing or (now < self._play_until_ts + 0.55) or (now - self._last_output_ts < 0.55)

    def start(self) -> None:
        if self._running:
            return
        if self._backend == "none":
            if self.on_error:
                self.on_error("Audio backend topilmadi (parecord/paplay, pw-cat yoki sounddevice kerak).")
            return
        self._running = True
        if self._backend in {"native", "pulse"} and self.mic_device == "auto":
            ensure_webrtc_denoised_source()
        self._in_thread = threading.Thread(target=self._run_input_loop, daemon=True, name="navox-mic")
        self._out_thread = threading.Thread(target=self._run_output_loop, daemon=True, name="navox-speaker")
        self._in_thread.start()
        self._out_thread.start()
        if self._backend in {"native", "pulse"}:
            self._watch_thread = threading.Thread(target=self._watch_sources_loop, daemon=True, name="navox-mic-watch")
            self._watch_thread.start()

    def stop(self) -> None:
        self._running = False
        self._capture_event.set()
        self._restart_input_event.set()
        self.clear_output()
        try:
            self._out_queue.put_nowait(None)
        except queue.Full:
            pass
        for t in (self._in_thread, self._out_thread):
            if t is not None and t.is_alive():
                t.join(timeout=0.35)
        for proc in (self._in_proc, self._out_proc):
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                except Exception:
                    pass
        self._in_proc = None
        self._out_proc = None
        self.dsp.close()

    def play_pcm(self, pcm24k_bytes: bytes) -> None:
        if not self._running or not pcm24k_bytes:
            return
        self._out_abort = False
        self._is_playing = True
        self._last_output_ts = time.monotonic()
        try:
            self._out_queue.put_nowait(pcm24k_bytes)
        except queue.Full:
            try:
                self._out_queue.get_nowait()
                self._out_queue.put_nowait(pcm24k_bytes)
            except queue.Empty:
                pass

    def play_chime(self, wake: bool = True) -> None:
        chime = (
            synthesize_chime(659.25, 987.77, 155)
            if wake
            else synthesize_chime(783.99, 493.88, 155)
        )
        self.play_pcm(chime)

    def play_timer_bell(self) -> None:
        self.play_pcm(synthesize_timer_bell())

    def clear_output(self) -> None:
        self._out_abort = True
        while not self._out_queue.empty():
            try:
                self._out_queue.get_nowait()
            except queue.Empty:
                break
        self.dsp.clear_far()
        self._is_playing = False
        self._play_until_ts = 0.0
        self._last_output_ts = 0.0
        proc = self._out_proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
        if self.on_output_level:
            self.on_output_level(0.0)
        if self.on_spectrum:
            self.on_spectrum("output", [0.0] * SPECTRUM_BARS)

    def _emit_mic(self, raw_data: bytes) -> None:
        if self._mic_muted or not self.on_mic_chunk:
            return
        raw_rms = compute_rms(raw_data)
        # Gate speaker bleed while playing + PulseAudio hardware buffer tail so Navox never interrupts itself
        echo_thresh = 0.095
        if self._echo_guard and self.is_playing and raw_rms < echo_thresh:
            self.on_mic_chunk(b"\x00" * len(raw_data), 0.0)
            if self.on_spectrum:
                self.on_spectrum("mic", [0.0] * SPECTRUM_BARS)
            return
        clean_data, rms = self.dsp.process(raw_data)
        if self.on_spectrum:
            spec = self.dsp._last_spectrum if (self.dsp._native_dsp.active and self.dsp.enabled) else compute_spectrum(clean_data)
            self.on_spectrum("mic", spec)
        self.on_mic_chunk(clean_data, rms)

    def _watch_sources_loop(self) -> None:
        """Detects USB/Bluetooth microphone plug/unplug and switches input automatically."""
        while self._running:
            time.sleep(1.5)
            if not self._running:
                break
            if not self._capture_enabled:
                continue
            sources = list_audio_sources()
            preferred = select_preferred_source(self.mic_device, sources, get_default_source())
            if preferred and preferred != self._current_source:
                if self.mic_device == "auto" and ("usb" in preferred.lower() or "bluez" in preferred.lower()):
                    try:
                        subprocess.run(["pactl", "set-default-source", preferred], capture_output=True, timeout=2)
                    except Exception:
                        pass
                self.refresh_input_device()

    def _run_input_loop(self) -> None:
        if self._backend == "sounddevice":
            try:
                import sounddevice as sd  # type: ignore

                def callback(indata, frames, time_info, status):
                    if not self._running:
                        return
                    self._emit_mic(bytes(indata))

                with sd.RawInputStream(
                    samplerate=INPUT_SAMPLE_RATE,
                    blocksize=INPUT_CHUNK_SAMPLES,
                    dtype="int16",
                    channels=CHANNELS,
                    callback=callback,
                ):
                    while self._running:
                        time.sleep(0.05)
                return
            except Exception as exc:
                if self.on_error:
                    self.on_error(f"Mikrofon xatosi: {exc}")
                return

        while self._running:
            if not self._capture_enabled:
                self._capture_event.wait(0.25)
                continue
            self._restart_input_event.clear()
            if self._backend == "native":
                sources = list_audio_sources()
                chosen = select_preferred_source(self.mic_device, sources, get_default_source())
                if chosen != self._current_source:
                    self._current_source = chosen
                    if self.on_mic_device_changed and chosen:
                        self.on_mic_device_changed(friendly_source_name(chosen))
                self._in_stream = NativeAudioStream.open_capture(
                    device=chosen,
                    sample_rate=INPUT_SAMPLE_RATE,
                    channels=CHANNELS,
                    latency_msec=40,
                )
                if self._in_stream is not None:
                    try:
                        while self._running and self._capture_enabled and not self._restart_input_event.is_set():
                            chunk = self._in_stream.read(INPUT_CHUNK_BYTES)
                            if not chunk:
                                break
                            self._emit_mic(chunk)
                    finally:
                        if self._in_stream is not None:
                            self._in_stream.close()
                            self._in_stream = None
                    if self._running and self._capture_enabled and not self._restart_input_event.is_set():
                        time.sleep(0.25)
                    continue
                self._backend = "pulse" if (shutil.which("parecord") and shutil.which("paplay")) else "pipewire"

            if self._backend == "pulse":
                sources = list_audio_sources()
                chosen = select_preferred_source(self.mic_device, sources, get_default_source())
                if chosen != self._current_source:
                    self._current_source = chosen
                    if self.on_mic_device_changed and chosen:
                        self.on_mic_device_changed(friendly_source_name(chosen))
                cmd = [
                    "parecord",
                    "--raw",
                    f"--rate={INPUT_SAMPLE_RATE}",
                    f"--channels={CHANNELS}",
                    "--format=s16le",
                    "--latency-msec=40",
                ]
                if chosen:
                    cmd.append(f"--device={chosen}")
            else:
                cmd = [
                    "pw-cat",
                    "--record",
                    "--raw",
                    f"--rate={INPUT_SAMPLE_RATE}",
                    f"--channels={CHANNELS}",
                    "--format=s16",
                    "-",
                ]

            try:
                self._in_proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    bufsize=0,
                )
                assert self._in_proc.stdout is not None
                while self._running and not self._restart_input_event.is_set():
                    chunk = self._in_proc.stdout.read(INPUT_CHUNK_BYTES)
                    if not chunk:
                        if self._in_proc.poll() is not None:
                            break
                        time.sleep(0.01)
                        continue
                    self._emit_mic(chunk)
            except Exception as exc:
                if self._running and self.on_error:
                    self.on_error(f"Audio yozish xatosi: {exc}")
            finally:
                if self._in_proc is not None and self._in_proc.poll() is None:
                    try:
                        self._in_proc.terminate()
                    except Exception:
                        pass
                self._in_proc = None

            if self._running and not self._restart_input_event.is_set():
                time.sleep(0.4)

    def _run_output_loop(self) -> None:
        if self._backend == "sounddevice":
            try:
                import sounddevice as sd  # type: ignore

                with sd.RawOutputStream(
                    samplerate=OUTPUT_SAMPLE_RATE,
                    dtype="int16",
                    channels=CHANNELS,
                ) as stream:
                    while self._running:
                        try:
                            chunk = self._out_queue.get(timeout=0.15)
                        except queue.Empty:
                            self._is_playing = False
                            if self.on_output_level:
                                self.on_output_level(0.0)
                            continue
                        if chunk is None:
                            break
                        self._is_playing = True
                        now = time.monotonic()
                        self._last_output_ts = now
                        self._play_until_ts = max(now, self._play_until_ts) + (len(chunk) / float(OUTPUT_SAMPLE_RATE * 2))
                        if self.on_output_level:
                            self.on_output_level(compute_rms(chunk))
                        if self.on_spectrum:
                            self.on_spectrum("output", compute_spectrum(chunk))
                        stream.write(chunk)
                return
            except Exception:
                pass

        if self._backend == "native":
            while self._running:
                stream = NativeAudioStream.open_playback(
                    device="",
                    sample_rate=OUTPUT_SAMPLE_RATE,
                    channels=CHANNELS,
                    latency_msec=45,
                )
                self._out_stream = stream
                if stream is None:
                    break
                try:
                    while self._running:
                        try:
                            chunk = self._out_queue.get(timeout=0.15)
                        except queue.Empty:
                            self._is_playing = False
                            if self.on_output_level:
                                self.on_output_level(0.0)
                            continue
                        if chunk is None:
                            return
                        if self._out_abort:
                            self._out_abort = False
                            break
                        self._is_playing = True
                        now = time.monotonic()
                        self._last_output_ts = now
                        self._play_until_ts = max(now, self._play_until_ts) + (len(chunk) / float(OUTPUT_SAMPLE_RATE * 2))
                        self.dsp.feed_far_pcm24k(chunk)
                        if self.on_output_level:
                            self.on_output_level(compute_rms(chunk))
                        if self.on_spectrum:
                            self.on_spectrum("output", compute_spectrum(chunk))
                        if not stream.write(chunk):
                            break
                finally:
                    stream.close()
                    if self._out_stream is stream:
                        self._out_stream = None
                if self._running:
                    time.sleep(0.03)
            if not self._running:
                return

        cmd = (
            [
                "paplay",
                "--raw",
                f"--rate={OUTPUT_SAMPLE_RATE}",
                f"--channels={CHANNELS}",
                "--format=s16le",
                "--latency-msec=50",
            ]
            if shutil.which("paplay")
            else [
                "pw-cat",
                "--playback",
                "--raw",
                f"--rate={OUTPUT_SAMPLE_RATE}",
                f"--channels={CHANNELS}",
                "--format=s16",
                "-",
            ]
        )
        while self._running:
            try:
                self._out_proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    bufsize=0,
                )
                assert self._out_proc.stdin is not None
                while self._running:
                    try:
                        chunk = self._out_queue.get(timeout=0.15)
                    except queue.Empty:
                        self._is_playing = False
                        if self.on_output_level:
                            self.on_output_level(0.0)
                        continue
                    if chunk is None:
                        return
                    self._is_playing = True
                    now = time.monotonic()
                    self._last_output_ts = now
                    self._play_until_ts = max(now, self._play_until_ts) + (len(chunk) / float(OUTPUT_SAMPLE_RATE * 2))
                    if self.on_output_level:
                        self.on_output_level(compute_rms(chunk))
                    if self.on_spectrum:
                        self.on_spectrum("output", compute_spectrum(chunk))
                    self._out_proc.stdin.write(chunk)
                    self._out_proc.stdin.flush()
            except Exception as exc:
                if self._running and self.on_error:
                    # Ignore expected broken pipe after clear_output() terminates paplay on barge-in
                    if "Broken pipe" not in str(exc):
                        self.on_error(f"Audio ijro xatosi: {exc}")
                time.sleep(0.08)
            finally:
                if self._out_proc is not None and self._out_proc.poll() is None:
                    try:
                        self._out_proc.terminate()
                    except Exception:
                        pass
                self._out_proc = None
