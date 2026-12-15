"""Adaptive speaker voiceprint and custom acoustic wake-word trainer (pure numpy)."""

from __future__ import annotations

import threading
from pathlib import Path

import numpy as np

from navox.core.audio import INPUT_SAMPLE_RATE, compute_rms

_NUM_BANDS = 24
_EMBED_DIM = _NUM_BANDS * 2 + 2  # mean + std mel-ish log bands + zcr + spectral centroid


def extract_voice_embedding(pcm16_bytes: bytes, sample_rate: int = INPUT_SAMPLE_RATE) -> np.ndarray | None:
    """Compute a normalized acoustic voiceprint vector from 16kHz PCM16 speech audio."""
    if not pcm16_bytes or len(pcm16_bytes) < 3200:  # < 100ms
        return None
    samples = np.frombuffer(pcm16_bytes, dtype=np.int16).astype(np.float32) / 32768.0
    # Trim leading/trailing silence using 15ms frames
    frame_len = int(sample_rate * 0.02)
    if samples.size < frame_len * 3:
        return None
    n_frames = samples.size // frame_len
    frames = samples[: n_frames * frame_len].reshape(n_frames, frame_len)
    frame_rms = np.sqrt(np.mean(frames**2, axis=1))
    thresh = max(0.012, float(np.max(frame_rms)) * 0.16)
    voiced = frames[frame_rms >= thresh]
    if voiced.shape[0] < 3:
        return None

    # Pre-emphasis + Hann window FFT per voiced frame
    window = np.hanning(frame_len).astype(np.float32)
    emphasized = np.concatenate([voiced[:, :1], voiced[:, 1:] - 0.95 * voiced[:, :-1]], axis=1)
    mag = np.abs(np.fft.rfft(emphasized * window, axis=1)) + 1e-6

    # Group into 24 log-spaced frequency bands (100 Hz .. 7200 Hz)
    freqs = np.fft.rfftfreq(frame_len, d=1.0 / sample_rate)
    edges = np.geomspace(100.0, min(7200.0, sample_rate * 0.45), _NUM_BANDS + 1)
    band_energies = np.zeros((voiced.shape[0], _NUM_BANDS), dtype=np.float32)
    for b in range(_NUM_BANDS):
        mask = (freqs >= edges[b]) & (freqs < edges[b + 1])
        if np.any(mask):
            band_energies[:, b] = np.log1p(np.mean(mag[:, mask], axis=1) * 10.0)
        else:
            nearest = int(np.argmin(np.abs(freqs - edges[b])))
            band_energies[:, b] = np.log1p(mag[:, nearest] * 10.0)

    # Cepstral mean normalization per frame to reduce microphone distance bias
    band_energies = band_energies - np.mean(band_energies, axis=1, keepdims=True)
    mean_vec = np.mean(band_energies, axis=0)
    std_vec = np.std(band_energies, axis=0)

    # Zero-crossing rate & normalized spectral centroid
    zcr = float(np.mean(np.abs(np.diff(np.signbit(voiced), axis=1))))
    centroid = float(np.sum(freqs * np.mean(mag, axis=0)) / (np.sum(np.mean(mag, axis=0)) + 1e-6)) / (sample_rate / 2.0)

    emb = np.concatenate([mean_vec, std_vec * 0.6, np.array([zcr * 2.0, centroid * 2.0], dtype=np.float32)])
    norm = float(np.linalg.norm(emb))
    if norm < 1e-6:
        return None
    return emb / norm


def extract_temporal_signature(pcm16_bytes: bytes, target_frames: int = 16) -> np.ndarray | None:
    """Extract a fixed-length temporal spectral signature for wake-phrase matching."""
    if not pcm16_bytes or len(pcm16_bytes) < 6400:
        return None
    samples = np.frombuffer(pcm16_bytes, dtype=np.int16).astype(np.float32) / 32768.0
    frame_len = 320  # 20ms
    n_frames = samples.size // frame_len
    if n_frames < 8:
        return None
    frames = samples[: n_frames * frame_len].reshape(n_frames, frame_len)
    rms = np.sqrt(np.mean(frames**2, axis=1))
    peak_idx = int(np.argmax(rms))
    thresh = max(0.010, float(rms[peak_idx]) * 0.16)
    is_voiced = rms >= thresh
    if int(np.sum(is_voiced)) < 6:
        return None
    # Expand around peak speech burst allowing brief <=160ms (8-frame) pauses between words (e.g. "Hey ... Navox")
    start_i = peak_idx
    gap = 0
    while start_i > 0:
        if is_voiced[start_i - 1]:
            start_i -= 1
            gap = 0
        elif gap < 8:
            start_i -= 1
            gap += 1
        else:
            break
    end_i = peak_idx
    gap = 0
    while end_i < n_frames - 1:
        if is_voiced[end_i + 1]:
            end_i += 1
            gap = 0
        elif gap < 8:
            end_i += 1
            gap += 1
        else:
            break
    sliced = frames[start_i : end_i + 1]
    if sliced.shape[0] < 6:
        return None

    win = np.hanning(frame_len).astype(np.float32)
    mag = np.log1p(np.abs(np.fft.rfft(sliced * win, axis=1))[:, 2:50] * 12.0)
    # Resample to fixed target_frames for fast cosine comparison
    idx = np.linspace(0, mag.shape[0] - 1, target_frames)
    resampled = np.array([np.interp(idx, np.arange(mag.shape[0]), mag[:, c]) for c in range(mag.shape[1])]).T
    flat = resampled.reshape(-1).astype(np.float32)
    flat -= np.mean(flat)
    norm = float(np.linalg.norm(flat))
    return (flat / norm) if norm > 1e-6 else None


class VoiceProfileEngine:
    """Stores, verifies, and continuously adapts to Shamshodbek's unique voice & wake phrase."""

    def __init__(self, profile_path: Path, verify_speaker: bool = True, threshold: float = 0.62) -> None:
        self.profile_path = Path(profile_path)
        self.profile_path.parent.mkdir(parents=True, exist_ok=True)
        self.verify_speaker = verify_speaker
        self.threshold = threshold
        self._lock = threading.RLock()
        self._anchor_emb: np.ndarray | None = None
        self._speaker_emb: np.ndarray | None = None
        self._wake_templates: list[np.ndarray] = []
        self._samples_count: int = 0
        self._adapt_count: int = 0
        self._load()

    def _load(self) -> None:
        if not self.profile_path.exists():
            return
        try:
            data = np.load(self.profile_path, allow_pickle=False)
            if "speaker_emb" in data and data["speaker_emb"].size == _EMBED_DIM:
                self._speaker_emb = data["speaker_emb"].astype(np.float32)
            if "anchor_emb" in data and data["anchor_emb"].size == _EMBED_DIM:
                self._anchor_emb = data["anchor_emb"].astype(np.float32)
            elif self._speaker_emb is not None:
                self._anchor_emb = self._speaker_emb.copy()
            if "wake_templates" in data and data["wake_templates"].size > 0:
                self._wake_templates = [row.astype(np.float32) for row in data["wake_templates"]]
            self._samples_count = int(data["samples_count"][0]) if "samples_count" in data else 0
            self._adapt_count = int(data["adapt_count"][0]) if "adapt_count" in data else 0
        except Exception:
            pass

    def _save(self) -> None:
        with self._lock:
            emb = self._speaker_emb if self._speaker_emb is not None else np.zeros((0,), dtype=np.float32)
            anchor = self._anchor_emb if self._anchor_emb is not None else emb
            tpls = (
                np.stack(self._wake_templates, axis=0)
                if self._wake_templates
                else np.zeros((0, 16 * 48), dtype=np.float32)
            )
            np.savez(
                self.profile_path,
                speaker_emb=emb,
                anchor_emb=anchor,
                wake_templates=tpls,
                samples_count=np.array([self._samples_count], dtype=np.int32),
                adapt_count=np.array([self._adapt_count], dtype=np.int32),
            )

    @property
    def is_enrolled(self) -> bool:
        with self._lock:
            return self._speaker_emb is not None and self._samples_count > 0

    def stats(self) -> dict:
        with self._lock:
            return {
                "enrolled": self.is_enrolled,
                "samples_count": self._samples_count,
                "adapt_count": self._adapt_count,
                "templates": len(self._wake_templates),
                "verify_speaker": self.verify_speaker,
                "threshold": self.threshold,
            }

    def clear(self) -> None:
        with self._lock:
            self._anchor_emb = None
            self._speaker_emb = None
            self._wake_templates = []
            self._samples_count = 0
            self._adapt_count = 0
            if self.profile_path.exists():
                self.profile_path.unlink()

    def enroll_sample(self, pcm16_bytes: bytes) -> dict:
        """Enroll a recorded wake-word sample (1.2-2.5s of 16kHz PCM16)."""
        if compute_rms(pcm16_bytes) < 0.01:
            return {"ok": False, "error": "Voice sample too quiet. Speak clearly near the mic."}

        emb = extract_voice_embedding(pcm16_bytes)
        if emb is None:
            return {"ok": False, "error": "Could not extract clear speech features. Try again."}

        tpl = extract_temporal_signature(pcm16_bytes)
        with self._lock:
            if self._speaker_emb is None:
                self._speaker_emb = emb
                self._anchor_emb = emb.copy()
            else:
                n = max(1, self._samples_count)
                blended = (self._speaker_emb * n + emb) / float(n + 1)
                normed = blended / max(1e-6, float(np.linalg.norm(blended)))
                self._speaker_emb = normed
                self._anchor_emb = normed.copy()
            self._samples_count += 1
            if tpl is not None:
                self._wake_templates.append(tpl)
                if len(self._wake_templates) > 8:
                    self._wake_templates = self._wake_templates[-8:]
            self._save()
            return {"ok": True, **self.stats()}

    def adapt_from_speech(self, pcm16_bytes: bytes) -> None:
        """Strictly adapt only on high-confidence matches anchored to the enrolled owner voiceprint."""
        if not self.verify_speaker:
            return
        emb = extract_voice_embedding(pcm16_bytes)
        if emb is None:
            return
        with self._lock:
            if self._speaker_emb is None or self._anchor_emb is None:
                return
            sim = float(np.dot(self._speaker_emb, emb))
            anchor_sim = float(np.dot(self._anchor_emb, emb))
            strict_gate = max(0.76, self.threshold + 0.12)
            # Only adapt when BOTH current & original studio anchor strongly match owner's voice
            if sim >= strict_gate and anchor_sim >= strict_gate:
                blended = 0.92 * self._speaker_emb + 0.05 * emb + 0.03 * self._anchor_emb
                self._speaker_emb = blended / max(1e-6, float(np.linalg.norm(blended)))
                self._adapt_count += 1
                if self._adapt_count % 5 == 0:
                    self._save()

    def score_speaker(self, pcm16_bytes: bytes) -> float:
        with self._lock:
            if self._speaker_emb is None:
                return 1.0
            emb = extract_voice_embedding(pcm16_bytes)
            if emb is None:
                return 0.0
            return float(np.clip(np.dot(self._speaker_emb, emb), 0.0, 1.0))

    def match_wake_template(self, pcm16_bytes: bytes) -> float:
        with self._lock:
            if not self._wake_templates:
                return 0.0
            tpl = extract_temporal_signature(pcm16_bytes)
            if tpl is None:
                return 0.0
            return float(max(np.dot(t, tpl) for t in self._wake_templates))
