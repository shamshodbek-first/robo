"""Offline Silero VAD + Sherpa-ONNX Keyword Spotter + Voiceprint Wake-Word Detector ('Hey Navox')."""

from __future__ import annotations

import hashlib
import json
import queue
import re
import tempfile
import threading
import time
from collections import deque
from pathlib import Path
from typing import Callable, Iterable

import numpy as np

from navox.config import PROJECT_ROOT
from navox.core.audio import INPUT_SAMPLE_RATE, compute_rms
from navox.core.voice_trainer import VoiceProfileEngine

_NAVOX_PHONETIC_VARIANTS = (
    "HEY NAVOX",
    "HEY NAVOCKS",
    "HEY NAVOKS",
    "HEY NAHVOX",
    "HEY NAHVOKS",
    "HEY NEVOX",
    "HEY NEVOKS",
    "HEY NAVARKS",
    "HEY NAVALX",
    "HEY NA VOX",
    "HEY NO LOOKS",
    "HEY NO ROCKS",
    "HEY NO WOOKS",
    "EY NAVOX",
    "EY NAVOKS",
)

_PHONETIC_TEXT_ALIASES = {
    "hey navox": {"hey navox", "hey navocks", "hey navoks", "hey nahvox", "hey nahvoks", "hey nevox", "hey nevoks"},
}

_GREET_WORDS = {"HEY", "EY", "HAY", "HI", "HE", "A", "SAY", "OK", "OKAY"}
_SPLIT_PREFIX_WORDS = _GREET_WORDS | {"IN", "THEY", "PAY", "THE", "PAIN", "AND", "WHEN", "I", "TRYING", "BEING"}
_SPLIT_NA_WORDS = {"NO", "NOW", "NA", "NE", "KNOW", "OUR", "THE", "THEIR", "A", "OF", "I"}
_SPLIT_VOX_WORDS = {"VOX", "VOKS", "VOCKS", "LOOKS", "ROCKS", "ROOKS", "WOOKS", "WOKS", "WALKS", "BOX", "FOX", "LOCKS", "BOCKS"}
_NAVOX_ASR_RE = re.compile(r"^K?N[AEIOUY]*(?:(?:V|W|B)[AEIOUWR]+[CKSXZ]+|EWKS)$")


class WakeWordDetector:
    """Listens locally via Silero VAD + Sherpa-ONNX KWS (Vosk fallback) + speaker voiceprint."""

    def __init__(
        self,
        model_path: Path,
        wake_words: Iterable[str],
        on_wake: Callable[[str], None],
        voice_profile: VoiceProfileEngine | None = None,
        cooldown_sec: float = 2.0,
        silero_vad_path: Path | None = None,
        sherpa_kws_dir: Path | None = None,
    ) -> None:
        self.model_path = Path(model_path)
        self.silero_vad_path = Path(silero_vad_path) if silero_vad_path else (PROJECT_ROOT / "models/silero_vad.onnx")
        self.sherpa_kws_dir = (
            Path(sherpa_kws_dir)
            if sherpa_kws_dir
            else (PROJECT_ROOT / "models/sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01")
        )
        self.on_wake = on_wake
        self.voice_profile = voice_profile
        self.cooldown_sec = cooldown_sec

        base_words = [w.strip().lower() for w in wake_words if w.strip()] or ["hey navox"]
        phrases = set(base_words)
        for bw in base_words:
            phrases.update(_PHONETIC_TEXT_ALIASES.get(bw, ()))
        self.phrases = sorted(phrases, key=len, reverse=True)
        self._grammar_json = json.dumps(sorted(phrases) + ["[unk]"])
        self._base_words = base_words

        self._active = False
        self._running = False
        self._last_wake_ts = 0.0
        self._audio_q: queue.Queue[bytes] = queue.Queue(maxsize=100)
        self._ring: deque[bytes] = deque(maxlen=45)
        self._thread: threading.Thread | None = None

        # Backend state: prefer Sherpa-ONNX + Silero VAD; fallback to Vosk
        self.backend = "none"
        self._kws = None
        self._kws_stream = None
        self._asr = None
        self._vad = None
        self._vad_buf = np.zeros(0, dtype=np.float32)
        self._pre_roll: deque[np.ndarray] = deque(maxlen=12)  # ~0.48s pre-speech context
        self._speech_samples: deque[np.ndarray] = deque(maxlen=70)
        self._speech_open = False
        self._vad_hangover_until = 0.0
        self._keywords_tmp_path: Path | None = None

        self._model = None
        self._recognizer = None
        self._native_wake = None
        self._available = False

        if self._init_sherpa():
            self.backend = "sherpa-onnx"
            self._available = True
        elif self._init_vosk():
            self.backend = "vosk"
            self._available = True
        elif self.voice_profile is not None and self.voice_profile.is_enrolled:
            self.backend = "voiceprint"

    def _pick_onnx(self, stem: str) -> Path | None:
        for suffix in (".onnx", ".int8.onnx"):
            candidate = self.sherpa_kws_dir / f"{stem}{suffix}"
            if candidate.is_file():
                return candidate
        return None

    def _build_sherpa_keywords(self, bpe_model: Path) -> Path:
        import sentencepiece as spm  # type: ignore

        sp = spm.SentencePieceProcessor()
        sp.load(str(bpe_model))

        lines: list[str] = []
        seen_toks: set[str] = set()
        for word in self._base_words:
            tag = "@" + "_".join(word.split())
            candidates = list(_NAVOX_PHONETIC_VARIANTS) if word == "hey navox" else [word.upper()]
            for variant in candidates:
                pieces = sp.encode([variant], out_type=str)[0]
                if not pieces:
                    continue
                tok_str = " ".join(pieces)
                if tok_str not in seen_toks:
                    seen_toks.add(tok_str)
                    lines.append(f"{tok_str} {tag}")

        target_dir = (
            self.voice_profile.profile_path.parent
            if self.voice_profile is not None
            else Path(tempfile.gettempdir())
        )
        target_dir.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha1("\n".join(sorted(seen_toks)).encode("utf-8")).hexdigest()[:8]
        kw_path = target_dir / f"sherpa_keywords_{digest}.txt"
        for old_kw in target_dir.glob("sherpa_keywords_*.txt"):
            if old_kw != kw_path:
                try:
                    old_kw.unlink()
                except Exception:
                    pass
        kw_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self._keywords_tmp_path = kw_path
        return kw_path

    def _init_sherpa(self) -> bool:
        if not self.sherpa_kws_dir.is_dir():
            return False
        tokens = self.sherpa_kws_dir / "tokens.txt"
        bpe_model = self.sherpa_kws_dir / "bpe.model"
        encoder = self._pick_onnx("encoder-epoch-12-avg-2-chunk-16-left-64")
        decoder = self._pick_onnx("decoder-epoch-12-avg-2-chunk-16-left-64")
        joiner = self._pick_onnx("joiner-epoch-12-avg-2-chunk-16-left-64")
        if not (tokens.is_file() and bpe_model.is_file() and encoder and decoder and joiner):
            return False
        try:
            import sherpa_onnx  # type: ignore

            kw_path = self._build_sherpa_keywords(bpe_model)
            capi_so = Path(sherpa_onnx.__file__).resolve().parent / "lib" / "libsherpa-onnx-c-api.so"
            if capi_so.is_file():
                from navox.core.native_bridge import NativeWakeEngine

                nw = NativeWakeEngine(
                    sherpa_capi_so=str(capi_so),
                    silero_vad_onnx=str(self.silero_vad_path) if self.silero_vad_path.is_file() else "",
                    kws_dir=str(self.sherpa_kws_dir),
                    keywords_file=str(kw_path),
                    sample_rate=INPUT_SAMPLE_RATE,
                )
                if nw.active:
                    self._native_wake = nw
                    return True

            self._kws = sherpa_onnx.KeywordSpotter(
                tokens=str(tokens),
                encoder=str(encoder),
                decoder=str(decoder),
                joiner=str(joiner),
                keywords_file=str(kw_path),
                num_threads=2,
                keywords_score=1.8,
                keywords_threshold=0.14,
                provider="cpu",
            )
            self._kws_stream = self._kws.create_stream()

            if self.silero_vad_path.is_file():
                vad_cfg = sherpa_onnx.VadModelConfig()
                vad_cfg.silero_vad.model = str(self.silero_vad_path)
                vad_cfg.silero_vad.threshold = 0.35
                vad_cfg.silero_vad.min_silence_duration = 0.40
                vad_cfg.silero_vad.min_speech_duration = 0.10
                self._vad = sherpa_onnx.VoiceActivityDetector(vad_cfg, buffer_size_in_seconds=60)

            enc_i8 = self.sherpa_kws_dir / "encoder-epoch-12-avg-2-chunk-16-left-64.int8.onnx"
            dec_i8 = self.sherpa_kws_dir / "decoder-epoch-12-avg-2-chunk-16-left-64.int8.onnx"
            joi_i8 = self.sherpa_kws_dir / "joiner-epoch-12-avg-2-chunk-16-left-64.int8.onnx"
            if enc_i8.is_file() and dec_i8.is_file() and joi_i8.is_file():
                self._asr = sherpa_onnx.OnlineRecognizer.from_transducer(
                    tokens=str(tokens),
                    encoder=str(enc_i8),
                    decoder=str(dec_i8),
                    joiner=str(joi_i8),
                    num_threads=2,
                    decoding_method="greedy_search",
                )
            return True
        except Exception:
            self._kws = None
            self._kws_stream = None
            self._vad = None
            return False

    def _new_recognizer(self) -> None:
        if self._native_wake is not None:
            self._native_wake.reset()
            return
        if self._kws is not None:
            self._kws_stream = self._kws.create_stream()
            self._speech_open = False
            self._vad_hangover_until = 0.0
            self._vad_buf = np.zeros(0, dtype=np.float32)
            self._pre_roll.clear()
            self._speech_samples.clear()
            if self._vad is not None:
                try:
                    self._vad.reset()
                except Exception:
                    pass
            return
        if self._model is None:
            return
        try:
            import vosk  # type: ignore

            try:
                rec = vosk.KaldiRecognizer(self._model, INPUT_SAMPLE_RATE, self._grammar_json)
            except Exception:
                rec = vosk.KaldiRecognizer(self._model, INPUT_SAMPLE_RATE)
            rec.SetWords(False)
            self._recognizer = rec
        except Exception:
            self._recognizer = None

    def _init_vosk(self) -> bool:
        if not self.model_path.exists():
            return False
        try:
            import vosk  # type: ignore

            vosk.SetLogLevel(-1)
            self._model = vosk.Model(str(self.model_path))
            self._new_recognizer()
            return self._recognizer is not None
        except Exception:
            self._recognizer = None
            return False

    @property
    def is_available(self) -> bool:
        return self._available or (self.voice_profile is not None and self.voice_profile.is_enrolled)

    @property
    def is_listening_for_wake(self) -> bool:
        return self._active

    def set_listening(self, active: bool) -> None:
        self._active = active
        if not active:
            while not self._audio_q.empty():
                try:
                    self._audio_q.get_nowait()
                except queue.Empty:
                    break
        else:
            self._new_recognizer()

    def start(self) -> None:
        if not self.is_available or self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True, name="navox-wakeword")
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        self._active = False
        if self._native_wake is not None:
            self._native_wake.close()
            self._native_wake = None

    def feed_pcm(self, pcm16_bytes: bytes) -> None:
        if not self._active or not pcm16_bytes:
            return
        try:
            self._audio_q.put_nowait(pcm16_bytes)
        except queue.Full:
            try:
                self._audio_q.get_nowait()
                self._audio_q.put_nowait(pcm16_bytes)
            except queue.Empty:
                pass

    def match_phrase(self, text: str) -> str | None:
        clean = " ".join(text.strip().lower().replace("_", " ").lstrip("@").split())
        if not clean or clean == "[unk]":
            return None
        words = set(clean.split())
        for phrase in self.phrases:
            if " " in phrase:
                if phrase in clean:
                    return phrase
            else:
                if phrase in words:
                    return phrase
        return None

    def _normalize_kws_result(self, raw: str) -> str | None:
        clean = raw.strip()
        if not clean:
            return None
        normalized = " ".join(clean.lstrip("@").replace("_", " ").lower().split())
        return self.match_phrase(normalized) or normalized

    def _decode_kws_ready(self) -> str | None:
        assert self._kws is not None and self._kws_stream is not None
        while self._kws.is_ready(self._kws_stream):
            self._kws.decode_stream(self._kws_stream)
            raw = self._kws.get_result(self._kws_stream)
            if raw:
                self._kws.reset_stream(self._kws_stream)
                return self._normalize_kws_result(raw)
        return None

    def _process_sherpa_chunk(self, chunk: bytes) -> str | None:
        if self._kws is None or self._kws_stream is None:
            return None
        samples = np.frombuffer(chunk, dtype=np.int16).astype(np.float32) / 32768.0
        if samples.size == 0:
            return None

        if self._vad is None:
            self._kws_stream.accept_waveform(INPUT_SAMPLE_RATE, samples)
            return self._decode_kws_ready()

        # Silero VAD gates KWS to real human speech, eliminating fan/ambient false triggers
        self._vad_buf = np.concatenate([self._vad_buf, samples])
        while self._vad_buf.size >= 512:
            self._vad.accept_waveform(self._vad_buf[:512])
            self._vad_buf = self._vad_buf[512:]
        while not self._vad.empty():
            self._vad.pop()

        now = time.monotonic()
        speech_now = bool(self._vad.is_speech_detected())
        if speech_now:
            self._vad_hangover_until = now + 0.70

        if speech_now or now < self._vad_hangover_until:
            if not self._speech_open:
                self._speech_open = True
                self._speech_samples.clear()
                for pre in self._pre_roll:
                    self._kws_stream.accept_waveform(INPUT_SAMPLE_RATE, pre)
                    self._speech_samples.append(pre)
                self._pre_roll.clear()
            self._kws_stream.accept_waveform(INPUT_SAMPLE_RATE, samples)
            self._speech_samples.append(samples)
            return self._decode_kws_ready()

        # Speech segment ended: flush with 0.8s tail + input_finished, then phonetic ASR fallback
        if self._speech_open:
            self._speech_open = False
            self._kws_stream.accept_waveform(INPUT_SAMPLE_RATE, np.zeros(int(0.80 * INPUT_SAMPLE_RATE), dtype=np.float32))
            self._kws_stream.input_finished()
            hit = self._decode_kws_ready()
            self._kws_stream = self._kws.create_stream()

            asr_text = ""
            if not hit and self._speech_samples:
                asr_text = self._decode_asr_segment(np.concatenate(list(self._speech_samples)))
                if self._asr_matches_phrase(asr_text):
                    hit = self._base_words[0] if self._base_words else "hey navox"
            self._speech_samples.clear()

            if not hit and self._ring:
                self._log_event(f"vad_end rms={compute_rms(b''.join(self._ring)):.3f} asr={asr_text!r} kws=None")
            elif hit and asr_text:
                self._log_event(f"asr_hit text={asr_text!r} -> {hit!r}")

            self._pre_roll.append(samples)
            return hit

        self._pre_roll.append(samples)
        return None

    def _decode_asr_segment(self, samples: np.ndarray) -> str:
        if self._asr is None or samples.size == 0:
            return ""
        try:
            st = self._asr.create_stream()
            st.accept_waveform(INPUT_SAMPLE_RATE, samples.astype(np.float32))
            st.accept_waveform(INPUT_SAMPLE_RATE, np.zeros(int(0.75 * INPUT_SAMPLE_RATE), dtype=np.float32))
            st.input_finished()
            while self._asr.is_ready(st):
                self._asr.decode_stream(st)
            return self._asr.get_result(st).strip()
        except Exception:
            return ""

    def _asr_matches_phrase(self, text: str) -> bool:
        if not text:
            return False
        if self.match_phrase(text):
            return True
        if "hey navox" not in self._base_words:
            return False
        words = [re.sub(r"[^A-Z]", "", w.upper()) for w in text.split()]
        words = [w for w in words if w]
        for i in range(len(words) - 1):
            if words[i] in _GREET_WORDS:
                w1 = words[i + 1]
                if _NAVOX_ASR_RE.match(w1):
                    return True
                if i + 2 < len(words) and _NAVOX_ASR_RE.match(w1 + words[i + 2]):
                    return True
            if (
                i + 2 < len(words)
                and words[i] in _SPLIT_PREFIX_WORDS
                and words[i + 1] in _SPLIT_NA_WORDS
                and words[i + 2] in _SPLIT_VOX_WORDS
            ):
                if words[i + 1] == "THE" and words[i + 2] in {"ROCKS", "LOOKS", "BOX", "LOCKS", "WALKS"}:
                    continue
                return True
        return False

    def detect_samples(self, samples: np.ndarray) -> str | None:
        """Offline/synchronous detection helper for WAV/audio verification (returns wake phrase or None)."""
        pcm = np.asarray(samples, dtype=np.float32).reshape(-1)
        if self._native_wake is not None and self._native_wake.active:
            self._native_wake.reset()
            pcm_i16 = (np.clip(pcm, -1.0, 1.0) * 32767.0).astype(np.int16)
            tail = np.zeros(int(0.8 * INPUT_SAMPLE_RATE), dtype=np.int16)
            full_bytes = np.concatenate([pcm_i16, tail]).tobytes()
            for off in range(0, len(full_bytes), 1280):
                ended, _seg, kw, asr_txt = self._native_wake.process_pcm16(full_bytes[off : off + 1280])
                if kw:
                    return self._normalize_kws_result(kw)
                if ended and self._asr_matches_phrase(asr_txt):
                    return self._base_words[0] if self._base_words else "hey navox"
            return None
        if self._kws is None:
            return None
        if self._vad is not None:
            self._vad.reset()
            vad_hit = False
            for i in range(0, pcm.size - 511, 512):
                self._vad.accept_waveform(pcm[i : i + 512])
                if self._vad.is_speech_detected():
                    vad_hit = True
            if not vad_hit:
                return None
        stream = self._kws.create_stream()
        stream.accept_waveform(INPUT_SAMPLE_RATE, pcm)
        stream.accept_waveform(INPUT_SAMPLE_RATE, np.zeros(int(0.8 * INPUT_SAMPLE_RATE), dtype=np.float32))
        stream.input_finished()
        while self._kws.is_ready(stream):
            self._kws.decode_stream(stream)
            raw = self._kws.get_result(stream)
            if raw:
                return self._normalize_kws_result(raw)
        return None

    def _speaker_allowed(self, ring_bytes: bytes, engine_matched: bool) -> tuple[bool, float]:
        if self.voice_profile is None or not self.voice_profile.is_enrolled or not self.voice_profile.verify_speaker:
            return True, 1.0
        score = self.voice_profile.score_speaker(ring_bytes)
        req = max(0.45, self.voice_profile.threshold - 0.12) if engine_matched else self.voice_profile.threshold
        return score >= req, score

    def _log_event(self, line: str) -> None:
        try:
            if self.voice_profile is not None:
                log_path = self.voice_profile.profile_path.parent / "wake_debug.log"
                with log_path.open("a", encoding="utf-8") as fh:
                    fh.write(f"{time.strftime('%H:%M:%S')} {line}\n")
        except Exception:
            pass

    def _loop(self) -> None:
        chunk_counter = 0
        while self._running:
            try:
                chunk = self._audio_q.get(timeout=0.2)
            except queue.Empty:
                continue
            if not self._active:
                continue

            self._ring.append(chunk)
            chunk_counter += 1
            matched: str | None = None
            heard_text = ""
            ring_bytes = b""

            if self._native_wake is not None and self._native_wake.active:
                try:
                    ended, seg_pcm, kw, asr_txt = self._native_wake.process_pcm16(chunk)
                    if kw:
                        matched = self._normalize_kws_result(kw)
                        heard_text = matched or kw
                    elif ended:
                        if asr_txt and self._asr_matches_phrase(asr_txt):
                            matched = self._base_words[0] if self._base_words else "hey navox"
                            heard_text = asr_txt
                            self._log_event(f"asr_hit text={asr_txt!r} -> {matched!r}")
                        else:
                            seg_rms = compute_rms(seg_pcm or b"".join(self._ring))
                            self._log_event(f"vad_end rms={seg_rms:.3f} asr={asr_txt!r} kws=None")
                    if matched and seg_pcm:
                        ring_bytes = seg_pcm
                except Exception:
                    self._new_recognizer()
                    continue
            elif self._kws is not None:
                try:
                    matched = self._process_sherpa_chunk(chunk)
                    if matched:
                        heard_text = matched
                except Exception:
                    self._new_recognizer()
                    continue
            elif self._recognizer is not None:
                try:
                    if self._recognizer.AcceptWaveform(chunk):
                        res = json.loads(self._recognizer.Result() or "{}")
                        heard_text = res.get("text", "")
                        matched = self.match_phrase(heard_text)
                    else:
                        part = json.loads(self._recognizer.PartialResult() or "{}")
                        heard_text = part.get("partial", "")
                        matched = self.match_phrase(heard_text)
                except Exception:
                    self._new_recognizer()
                    continue

            if not ring_bytes and (matched or chunk_counter % 8 == 0):
                ring_bytes = b"".join(self._ring)

            if matched and ring_bytes:
                allowed, sp_score = self._speaker_allowed(ring_bytes, engine_matched=True)
                self._log_event(f"{self.backend}='{heard_text}' match='{matched}' sp={sp_score:.2f} ok={allowed}")
                if not allowed:
                    matched = None

            # Acoustic template fallback ONLY when neural/Vosk recognizers are unavailable
            if (
                not matched
                and self._kws is None
                and self._recognizer is None
                and ring_bytes
                and compute_rms(ring_bytes) >= 0.014
                and self.voice_profile
                and self.voice_profile.is_enrolled
            ):
                tpl_sim = self.voice_profile.match_wake_template(ring_bytes)
                if tpl_sim >= 0.80:
                    allowed, sp_score = self._speaker_allowed(ring_bytes, engine_matched=False)
                    self._log_event(f"tpl={tpl_sim:.2f} sp={sp_score:.2f} ok={allowed}")
                    if allowed:
                        matched = "voiceprint"

            if matched:
                now = time.monotonic()
                if now - self._last_wake_ts >= self.cooldown_sec:
                    self._last_wake_ts = now
                    self._active = False
                    if self.voice_profile and ring_bytes:
                        self.voice_profile.adapt_from_speech(ring_bytes)
                    self._new_recognizer()
                    self.on_wake(matched)
