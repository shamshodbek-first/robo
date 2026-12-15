"""Configuration management for Navox AI."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("NAVOX_DATA_DIR", PROJECT_ROOT / "data"))
ENV_FILE = PROJECT_ROOT / ".env"

AVAILABLE_VOICES = [
    "Aoede",
    "Puck",
    "Charon",
    "Kore",
    "Fenrir",
    "Zephyr",
    "Leda",
    "Orus",
]


def _default_vosk_model() -> Path:
    candidates = [
        Path.home() / ".local/share/vosk/vosk-model-small-en-us-0.15",
        PROJECT_ROOT / "models/vosk-model-small-en-us-0.15",
    ]
    for c in candidates:
        if c.exists():
            return c
    return candidates[0]


def _default_silero_vad_model() -> Path:
    candidates = [
        PROJECT_ROOT / "models/silero_vad.onnx",
        Path.home() / ".local/share/navox/silero_vad.onnx",
    ]
    for c in candidates:
        if c.exists():
            return c
    return candidates[0]


def _default_sherpa_kws_dir() -> Path:
    candidates = [
        PROJECT_ROOT / "models/sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01",
        Path.home() / ".local/share/navox/sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01",
    ]
    for c in candidates:
        if c.exists():
            return c
    return candidates[0]


def load_env_file(env_path: Path = ENV_FILE) -> None:
    """Load key=value pairs from .env without requiring python-dotenv."""
    if not env_path.exists():
        return
    try:
        from dotenv import load_dotenv  # type: ignore

        load_dotenv(env_path, override=False)
        return
    except ImportError:
        pass

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


def save_env_value(key: str, value: str, env_path: Path = ENV_FILE) -> None:
    """Persist or update an environment variable in .env and current os.environ."""
    os.environ[key] = value
    if not env_path.exists():
        example = PROJECT_ROOT / ".env.example"
        if example.exists():
            env_path.write_text(example.read_text(encoding="utf-8"), encoding="utf-8")
        else:
            env_path.write_text("", encoding="utf-8")

    lines = env_path.read_text(encoding="utf-8").splitlines()
    updated = False
    new_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            existing_key, _, _ = stripped.partition("=")
            if existing_key.strip() == key:
                new_lines.append(f"{key}={value}")
                updated = True
                continue
        new_lines.append(line)

    if not updated:
        new_lines.append(f"{key}={value}")
    env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")


@dataclass
class NavoxConfig:
    """Runtime settings for Navox AI."""

    gemini_api_key: str = ""
    assistant_name: str = "Navox"
    user_name: str = "Shamshodbek"
    default_language: str = "en"
    preferred_languages: list[str] = field(default_factory=lambda: ["en", "uz"])
    live_model: str = "gemini-3.8-live"
    fallback_live_model: str = (
        "gemini-3.1-flash-live-preview,gemini-2.5-flash-native-audio-preview-12-2025"
    )
    thinking_level: str = "MEDIUM"
    text_model: str = "gemini-3-flash-preview"
    voice_name: str = "Charon"
    listen_mode: str = "wake_word"  # wake_word | continuous_vad | push_to_talk
    wake_words: list[str] = field(
        default_factory=lambda: ["hey navox"]
    )
    wake_word_enabled: bool = True
    speaker_verify_enabled: bool = True
    speaker_threshold: float = 0.62
    idle_sleep_seconds: int = 45
    voice_clarity_dsp: bool = True
    vad_threshold: float = 0.015
    silence_ms: int = 900
    mic_device: str = "auto"
    live_vision_interval_sec: float = 1.8
    uz_tts_voice: str = "uz-UZ-MadinaNeural"
    en_tts_voice: str = "en-US-AriaNeural"
    confirm_risky_commands: bool = True
    wake_sound_enabled: bool = False
    screen_aura_enabled: bool = True
    reduce_interruptions_enabled: bool = False
    developer_mode_enabled: bool = False
    foundation_api_enabled: bool = False
    foundation_api_port: int = 8765
    vosk_model_path: Path = field(default_factory=_default_vosk_model)
    silero_vad_path: Path = field(default_factory=_default_silero_vad_model)
    sherpa_kws_dir: Path = field(default_factory=_default_sherpa_kws_dir)
    data_dir: Path = DATA_DIR
    db_path: Path = field(init=False)
    voiceprint_path: Path = field(init=False)
    indexed_dirs: list[Path] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_dir / "navox_memory.db"
        self.voiceprint_path = self.data_dir / "voiceprint.npz"
        if not self.indexed_dirs:
            home = Path.home()
            self.indexed_dirs = [
                d for d in (home / "Documents",) if d.exists()
            ]

    def preferred_languages_display(self) -> list[str]:
        """Return human-readable Preferred Languages (defaulting to English and Uzbek)."""
        label_map = {
            "en": "English",
            "english": "English",
            "uz": "Uzbek",
            "uzbek": "Uzbek",
            "o'zbek": "Uzbek",
            "ru": "Russian",
            "russian": "Russian",
            "tr": "Turkish",
            "turkish": "Turkish",
            "ar": "Arabic",
            "arabic": "Arabic",
            "de": "German",
            "german": "German",
            "es": "Spanish",
            "spanish": "Spanish",
            "fr": "French",
            "french": "French",
        }
        out: list[str] = []
        for item in self.preferred_languages or ["en", "uz"]:
            clean = item.strip()
            if not clean:
                continue
            pretty = label_map.get(clean.lower(), clean)
            if pretty not in out:
                out.append(pretty)
        return out or ["English", "Uzbek"]

    def live_model_candidates(self) -> list[str]:
        """Return deduplicated Live API models ordered by intelligence, ending in 1M-TPM fallback."""
        out: list[str] = []
        for item in [self.live_model, *(m.strip() for m in self.fallback_live_model.split(","))]:
            clean = item.strip()
            if clean and clean not in out:
                out.append(clean)
        return out or ["gemini-2.5-flash-native-audio-preview-12-2025"]

    @classmethod
    def load(cls) -> "NavoxConfig":
        load_env_file()
        wake_raw = os.environ.get(
            "NAVOX_WAKE_WORDS", "hey navox"
        )
        wake_words = [w.strip().lower() for w in wake_raw.split(",") if w.strip()]
        vosk_override = os.environ.get("NAVOX_VOSK_MODEL", "").strip()
        silero_override = os.environ.get("NAVOX_SILERO_VAD", "").strip()
        kws_override = os.environ.get("NAVOX_SHERPA_KWS_DIR", "").strip()
        lang_raw = os.environ.get("NAVOX_PREFERRED_LANGUAGES", "en,uz")
        pref_langs = [x.strip() for x in lang_raw.split(",") if x.strip()] or ["en", "uz"]
        return cls(
            gemini_api_key=os.environ.get("GEMINI_API_KEY", "").strip(),
            assistant_name=os.environ.get("NAVOX_NAME", "Navox").strip() or "Navox",
            user_name=os.environ.get("NAVOX_USER_NAME", os.environ.get("USER", "User")).strip(),
            default_language=os.environ.get("NAVOX_DEFAULT_LANGUAGE", "en").strip(),
            preferred_languages=pref_langs,
            live_model=os.environ.get(
                "NAVOX_LIVE_MODEL", "gemini-3.8-live"
            ).strip(),
            fallback_live_model=os.environ.get(
                "NAVOX_FALLBACK_LIVE_MODEL",
                "gemini-3.1-flash-live-preview,gemini-2.5-flash-native-audio-preview-12-2025",
            ).strip(),
            thinking_level=os.environ.get("NAVOX_THINKING_LEVEL", "MEDIUM").strip().upper() or "MEDIUM",
            text_model=os.environ.get("NAVOX_TEXT_MODEL", "gemini-3-flash-preview").strip(),
            voice_name=os.environ.get("NAVOX_VOICE", "Charon").strip(),
            listen_mode=os.environ.get("NAVOX_LISTEN_MODE", "wake_word").strip(),
            wake_words=wake_words,
            wake_word_enabled=os.environ.get("NAVOX_WAKE_WORD_ENABLED", "true").lower()
            in {"1", "true", "yes", "on"},
            speaker_verify_enabled=os.environ.get("NAVOX_SPEAKER_VERIFY", "true").lower()
            in {"1", "true", "yes", "on"},
            speaker_threshold=float(os.environ.get("NAVOX_SPEAKER_THRESHOLD", "0.62")),
            idle_sleep_seconds=int(os.environ.get("NAVOX_IDLE_SLEEP_SEC", "45")),
            voice_clarity_dsp=os.environ.get("NAVOX_VOICE_CLARITY", "true").lower()
            in {"1", "true", "yes", "on"},
            vad_threshold=float(os.environ.get("NAVOX_VAD_THRESHOLD", "0.015")),
            silence_ms=int(os.environ.get("NAVOX_SILENCE_MS", "900")),
            mic_device=os.environ.get("NAVOX_MIC_DEVICE", "auto").strip() or "auto",
            live_vision_interval_sec=float(os.environ.get("NAVOX_LIVE_VISION_SEC", "1.8")),
            uz_tts_voice=os.environ.get("NAVOX_UZ_TTS_VOICE", "uz-UZ-MadinaNeural").strip(),
            en_tts_voice=os.environ.get("NAVOX_EN_TTS_VOICE", "en-US-AriaNeural").strip(),
            confirm_risky_commands=os.environ.get("NAVOX_CONFIRM_RISKY_COMMANDS", "true").lower()
            in {"1", "true", "yes", "on"},
            wake_sound_enabled=os.environ.get("NAVOX_WAKE_SOUND", "false").lower()
            in {"1", "true", "yes", "on"},
            screen_aura_enabled=os.environ.get("NAVOX_SCREEN_AURA", "true").lower()
            in {"1", "true", "yes", "on"},
            reduce_interruptions_enabled=os.environ.get("NAVOX_REDUCE_INTERRUPTIONS", "false").lower()
            in {"1", "true", "yes", "on"},
            developer_mode_enabled=os.environ.get("NAVOX_DEVELOPER_MODE", "false").lower()
            in {"1", "true", "yes", "on"},
            foundation_api_enabled=os.environ.get("NAVOX_FOUNDATION_API", "false").lower()
            in {"1", "true", "yes", "on"},
            foundation_api_port=int(os.environ.get("NAVOX_FOUNDATION_PORT", "8765")),
            vosk_model_path=Path(vosk_override).expanduser() if vosk_override else _default_vosk_model(),
            silero_vad_path=Path(silero_override).expanduser() if silero_override else _default_silero_vad_model(),
            sherpa_kws_dir=Path(kws_override).expanduser() if kws_override else _default_sherpa_kws_dir(),
        )
