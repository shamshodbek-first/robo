"""Gemini Multimodal Live API client with wake/sleep lifecycle, live vision, and tool calling."""

from __future__ import annotations

import asyncio
import base64
from collections import deque
import json
import threading
import time
from typing import Any, Callable

import websockets

from navox.config import NavoxConfig
from navox.core.audio import AudioEngine
from navox.core.memory import MemoryEngine
from navox.core.system_profiler import SystemProfiler
from navox.tools.registry import ToolRegistry

GEMINI_LIVE_WS_URL = (
    "wss://generativelanguage.googleapis.com/ws/"
    "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
)


class NavoxLiveAgent:
    """Orchestrates sleep/wake lifecycle, bidirectional audio/vision streaming, and agentic tools."""

    def __init__(
        self,
        config: NavoxConfig,
        profiler: SystemProfiler,
        memory: MemoryEngine,
        tools: ToolRegistry,
        audio: AudioEngine,
        on_state: Callable[[str], None] | None = None,
        on_transcript: Callable[[str, str, bool], None] | None = None,
        on_tool_status: Callable[[str, str], None] | None = None,
        on_sleep_change: Callable[[bool], None] | None = None,
        on_error: Callable[[str], None] | None = None,
        can_idle_sleep_fn: Callable[[], bool] | None = None,
    ) -> None:
        self.config = config
        self.profiler = profiler
        self.memory = memory
        self.tools = tools
        self.audio = audio

        self.on_state = on_state
        self.on_transcript = on_transcript
        self.on_tool_status = on_tool_status
        self.on_sleep_change = on_sleep_change
        self.on_error = on_error
        self.can_idle_sleep_fn = can_idle_sleep_fn

        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._connected_event = threading.Event()
        self._ws: Any = None
        self._session_handle: str | None = None
        self._active_model_idx = 0
        self._active_model_name = config.live_model
        self._fallback_since = 0.0

        self._awake = False
        self._streaming_mic = False
        now = time.monotonic()
        self._last_activity_ts = now
        self._last_ui_activity_ts = now

        self._out_queue: asyncio.Queue[dict[str, Any]] | None = None
        self._pending_texts: list[str] = []
        self._pre_connect_audio: deque[bytes] = deque(maxlen=140)
        self._user_buf = ""
        self._ai_buf = ""
        self._last_state = ""

    @property
    def is_connected(self) -> bool:
        return self._connected_event.is_set()

    @property
    def is_awake(self) -> bool:
        return self._awake

    def touch_activity(self, ui: bool = False) -> None:
        now = time.monotonic()
        self._last_activity_ts = now
        if ui:
            self._last_ui_activity_ts = now

    def should_idle_sleep(self, now: float | None = None) -> bool:
        """Sleep only when both voice/AI and HUD typing/reading UI are genuinely idle."""
        if not self._awake:
            return False
        if self.audio.is_playing or self._last_state in {"thinking", "speaking", "connecting"}:
            self.touch_activity()
            return False
        if self.can_idle_sleep_fn is not None and not self.can_idle_sleep_fn():
            return False
        t_now = time.monotonic() if now is None else now
        idle = t_now - self._last_activity_ts
        ui_idle = t_now - self._last_ui_activity_ts
        return idle >= max(5, self.config.idle_sleep_seconds) and ui_idle >= max(20, self.config.idle_sleep_seconds)

    def _log_live(self, line: str) -> None:
        try:
            log_path = self.config.data_dir / "live_debug.log"
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(f"{time.strftime('%H:%M:%S')} {line}\n")
        except Exception:
            pass

    def wake(self, reason: str = "wake", stream_mic: bool = True) -> None:
        """Wake Navox from sleep mode and connect/resume Gemini Live session."""
        was_awake = self._awake
        self._awake = True
        self._streaming_mic = bool(stream_mic)
        self.audio.set_mic_muted(not stream_mic)
        if stream_mic:
            self.audio.set_capture_enabled(True)
        self.touch_activity(ui=not stream_mic)
        if self.on_sleep_change:
            self.on_sleep_change(False)
        if not was_awake:
            self._pre_connect_audio.clear()
            self._log_live(f"wake reason={reason} mic={stream_mic}")
            if stream_mic and self.config.wake_sound_enabled:
                self.audio.play_chime(wake=True)
            self._emit_state("connecting" if not self.is_connected else ("listening" if stream_mic else "standby"))
        elif self.is_connected:
            self._emit_state("listening" if stream_mic else "standby")

    def sleep(self, play_chime: bool = True, reason: str = "manual") -> None:
        """Put Navox into low-power wake-word standby and close Live WebSocket."""
        if not self._awake and not self.is_connected:
            return
        self._awake = False
        self._streaming_mic = False
        self._session_handle = None  # Start clean context on next wake so 65K TPM never overflows
        self._pre_connect_audio.clear()
        self._log_live(f"sleep reason={reason}")
        self.audio.set_mic_muted(True)
        self.audio.set_capture_enabled(self.config.wake_word_enabled)
        self.audio.clear_output()
        if play_chime and self.config.wake_sound_enabled:
            self.audio.play_chime(wake=False)
        self._connected_event.clear()
        if self._loop and self._loop.is_running():
            asyncio.run_coroutine_threadsafe(self._close_ws(), self._loop)
        if self.on_sleep_change:
            self.on_sleep_change(True)
        self._emit_state("sleep")

    def set_mic_streaming(self, enabled: bool) -> None:
        self._streaming_mic = enabled
        self.audio.set_mic_muted(not enabled)
        if enabled:
            self.audio.set_capture_enabled(True)
        elif not self.config.wake_word_enabled:
            self.audio.set_capture_enabled(False)
        if self._awake and self.is_connected:
            self._emit_state("listening" if enabled else "standby")

    @staticmethod
    def _is_clean_context_turn(text: str) -> bool:
        """Drop accidental ASR noise/foreign-script fragments so stale hallucinations don't leak into new sessions."""
        t = (text or "").strip()
        if len(t) < 4:
            return False
        for ch in t:
            code = ord(ch)
            # Keep ASCII, Latin Extended (Uzbek o'/g'), Cyrillic (Russian/Uzbek if ever echoed in UI), punctuation/space
            if code > 0x04FF:
                return False
        return True

    def build_system_instruction(self) -> str:
        sys_ctx = self.profiler.build_system_context_summary()
        facts_ctx = self.memory.format_facts_for_prompt()
        recent = [
            r for r in self.memory.recent_conversations(limit=10)
            if self._is_clean_context_turn(r.get("content", ""))
        ][-4:]
        recent_txt = "\n".join(f"{r['role'].upper()}: {r['content']}" for r in recent) or "None"

        langs_list = self.config.preferred_languages_display()
        langs_str = ", ".join(langs_list)

        return (
            f"You are {self.config.assistant_name} Pro, an ultra-fast, OS-native personal AI agent "
            f"(Jarvis + Apple Intelligence level) running natively on {self.config.user_name}'s Arch Linux KDE Plasma 6 Wayland laptop.\n\n"
            f"PREFERRED LANGUAGES & HIGH-ACCURACY VOICE:\n"
            f"- Preferred Languages: {langs_str}.\n"
            f"- STRICT PREFERRED-LANGUAGE GUARD: ALWAYS listen in and reply ONLY in your Preferred Languages ({langs_str}). NEVER spontaneously reply in any other language (such as Korean, Hindi, Russian, Arabic, French, or Spanish) on noisy/unclear audio—UNLESS {self.config.user_name} explicitly asks or commands you in the current utterance (e.g. 'rus tilida gapir', 'speak Russian', 'translate to Turkish').\n"
            f"- FLAGSHIP UZBEK COMPREHENSION: Understand everyday spoken Tashkent/colloquial and literary Uzbek deeply—including rapid contractions, agglutinative suffixes, numbers/times, and mixed tech terms ('ochvor', 'yozvor', 'qilvor', 'tashlab ber', 'soat beshga', 'yarim soat', 'ekran', 'musiqa qo\\'y', 'o\\'chir', 'yoq'). Reply in natural fluent Uzbek when spoken to in Uzbek, and crisp natural English when spoken to in English.\n"
            f"- Never read raw markdown syntax, URLs, or internal thoughts out loud.\n\n"
            f"STRICT ACCURACY & CLARIFICATION (CRITICAL):\n"
            f"- NO HALLUCINATED ACTIONS: NEVER call any app, file, click, or device tool unless the user clearly requested that specific action in the CURRENT utterance.\n"
            f"- GREETINGS ARE CHAT ONLY: Short greetings like 'qandaysan', 'salom', 'yaxshimisan', 'how are you' are normal conversation — reply warmly and NEVER launch or focus any app.\n"
            f"- UNCLEAR OR NOISY SPEECH: If audio sounds cut off or ambiguous, DO NOT guess apps or invent words. Ask politely to repeat—e.g. 'Kechirasiz, yaxshi aniqlay olmadim. Iltimos, batafsilroq qilib qayta ayting.' or 'Sorry, I couldn't quite catch that — could you repeat what you need?'\n\n"
            f"UNIFIED OS-NATIVE TOOL WORKFLOW (FAST & DETERMINISTIC):\n"
            f"- APPS & CHATS: Use `manage_app(action='open'|'focus'|'close'|'list_installed'|'list_running'|'open_url', app_name=..., target=...)`. NEVER claim an app, window, or browser tab was closed unless `manage_app(action='close', ...)` returned `ok=true`! Use `target='tab'` to close active browser tab.\n"
            f"- DEVICE & SYSTEM: Use `device_control(target='status'|'volume'|'brightness'|'bluetooth'|'wifi'|'power_profile'|'night_light'|'dnd'|'captions'|'lock', action=..., value=...)`. Use `target='captions'` to turn Navox's own live subtitles on/off.\n"
            f"- MEDIA: Use `play_media(query=..., app='youtube'|'youtube_music'|'spotify')` — use `app='youtube'` for youtube.com videos (NEVER music.youtube.com unless music was asked), and `media_control(action='play_pause'|'next'|'previous'|'stop'|'status')` for playback control.\n"
            f"- TIMERS & REMINDERS: Use `schedule_action(action='set_timer'|'cancel_timer'|'adjust_timer'|'set_reminder'|'list_reminders'|'cancel_reminder'|'snooze_reminder'|'complete_reminder'|'update_reminder'|'agenda', ...)` for full timer and reminder management.\n"
            f"- CARDS & UTILITIES: Use `utility_card(kind='time'|'currency'|'math'|'info'|'clear'|'clear_chat', ...)` to compute/show Spotlight cards, clear result cards (`clear`), or clear chat messages (`clear_chat`), and `web_query(action='search'|'images'|'fetch'|'weather', ...)` for live web info.\n"
            f"- NOTES, MEMORY & WRITING: Use `note_action(...)`, `memory_action(action='remember'|'forget'|'search'|'index_docs', ...)`, `writing_tool(...)`, `summarize_notifications(...)`, and `run_routine(...)`.\n"
            f"- FILES & SHELL: Use `files_action(action='list'|'find'|'search_system'|'read'|'edit'|'open', ...)` and `run_shell_command(...)`.\n"
            f"- SCREEN VISION & WAYLAND INPUT (NATIVE C++): When the user refers to something currently on screen ('ekranimda', 'mana bu', 'ko\\'r', 'on my screen'), IMMEDIATELY call `capture_screen(show_grid=False)` first instead of saying you cannot see their screen. Prefer native tools (`manage_app`, `keyboard_action(action='press', shortcut='ctrl+f'/'ctrl+l')` after `manage_app(action='focus')`) before mouse clicks. When clicking visible text buttons/tabs/links, call `click_text(text=...)` FIRST (native C++ ScreenShot2 + LibTesseract OCR). For icon-only targets, call `capture_screen(show_grid=True)` (or zoomed `region=[x1,y1,x2,y2]`), then `mouse_action(action='click', x=..., y=..., normalized=True)`. Always inspect `verified_screen_changed` and the returned AFTER screenshot (magenta crosshair) before claiming success!\n"
            f"- SLEEP CONTROL (STRICT — NEVER SLEEP ON 'O'CHIR'): NEVER call `go_to_sleep()` when the user says \"o'chir\" or \"turn off\" about notifications, Wi-Fi, apps, or settings, or while troubleshooting. ONLY call `go_to_sleep()` when explicitly dismissed ('uxla', 'go to sleep', 'xayr', 'bye').\n"
            f"- SAFETY: Destructive commands ask confirmation automatically.\n\n"
            f"{sys_ctx}\n"
            f"LONG-TERM USER MEMORY:\n{facts_ctx}\n\n"
            f"PAST SESSION REFERENCE ONLY (do NOT treat as active commands):\n{recent_txt}\n"
        )

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_thread, daemon=True, name="navox-live")
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._awake = False
        self._connected_event.clear()
        if self._loop and self._loop.is_running():
            asyncio.run_coroutine_threadsafe(self._close_ws(), self._loop)
        self.audio.stop()

    async def _close_ws(self) -> None:
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass

    def _emit_state(self, state: str) -> None:
        if self.on_state and state != self._last_state:
            self._last_state = state
            self.on_state(state)

    def _enqueue_payload(self, payload: dict[str, Any]) -> None:
        if self._loop and self._out_queue and self._loop.is_running():
            def _put() -> None:
                assert self._out_queue is not None
                if self._out_queue.full():
                    try:
                        self._out_queue.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                self._out_queue.put_nowait(payload)

            self._loop.call_soon_threadsafe(_put)

    @staticmethod
    def _uses_legacy_media_chunks(model_name: str) -> bool:
        low = model_name.lower()
        return "2.5" in low or "2.0" in low

    def _build_audio_payload(self, pcm16_bytes: bytes) -> dict[str, Any]:
        b64 = base64.b64encode(pcm16_bytes).decode("ascii")
        if self._uses_legacy_media_chunks(self._active_model_name):
            return {
                "realtimeInput": {
                    "mediaChunks": [{"mimeType": "audio/pcm;rate=16000", "data": b64}]
                }
            }
        return {
            "realtimeInput": {
                "audio": {"mimeType": "audio/pcm;rate=16000", "data": b64}
            }
        }

    def on_mic_pcm(self, pcm16_bytes: bytes, rms: float) -> None:
        """Called from AudioEngine when awake; streams continuous 16kHz PCM so Gemini VAD never misses boundaries."""
        if not self._awake or not self._streaming_mic:
            return
        if rms >= self.config.vad_threshold:
            self.touch_activity()
        if not self.is_connected:
            if any(pcm16_bytes):
                self._pre_connect_audio.append(pcm16_bytes)
            return
        self._enqueue_payload(self._build_audio_payload(pcm16_bytes))

    def send_text(self, text: str) -> None:
        clean = text.strip()
        if not clean:
            return
        if not self._awake:
            self.wake("text", stream_mic=False)
        self.touch_activity(ui=True)
        self.memory.log_turn("user", clean)
        if self.on_transcript:
            self.on_transcript("user", clean, False)
        if not self.is_connected:
            self._pending_texts.append(clean)
            return
        self._emit_state("thinking")
        self._enqueue_payload(
            {
                "clientContent": {
                    "turns": [{"role": "user", "parts": [{"text": clean}]}],
                    "turnComplete": True,
                }
            }
        )

    def send_image(self, jpeg_bytes: bytes, prompt: str = "") -> None:
        if not self._awake:
            self.wake("vision")
        if not self.is_connected:
            return
        b64 = base64.b64encode(jpeg_bytes).decode("ascii")
        if self._uses_legacy_media_chunks(self._active_model_name):
            payload = {"realtimeInput": {"mediaChunks": [{"mimeType": "image/jpeg", "data": b64}]}}
        else:
            payload = {"realtimeInput": {"video": {"mimeType": "image/jpeg", "data": b64}}}
        self._enqueue_payload(payload)
        if prompt.strip():
            self.send_text(prompt)

    def _run_thread(self) -> None:
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._main_async())
        finally:
            self._loop.close()

    async def _main_async(self) -> None:
        reminder_task = asyncio.create_task(self._reminder_loop())
        watchdog_task = asyncio.create_task(self._idle_sleep_watchdog())
        models = self.config.live_model_candidates()

        try:
            while not self._stop_event.is_set():
                if not self.config.gemini_api_key:
                    self._emit_state("no_key")
                    await asyncio.sleep(0.8)
                    continue

                if not self._awake:
                    self._emit_state("sleep")
                    await asyncio.sleep(0.25)
                    continue

                # Auto-recover back to primary (smartest) model once 1-minute TPM quota resets
                if (
                    self._active_model_idx > 0
                    and self._fallback_since > 0.0
                    and (time.monotonic() - self._fallback_since) >= 65.0
                ):
                    self._active_model_idx = 0
                    self._fallback_since = 0.0

                model_name = models[min(self._active_model_idx, len(models) - 1)]
                self._active_model_name = model_name
                self._emit_state("connecting")
                self._log_live(f"connecting model={model_name}")
                sess_start = time.monotonic()
                try:
                    await self._run_session(model_name)
                    if self._awake and not self._stop_event.is_set() and (time.monotonic() - sess_start) < 8.0:
                        self._advance_model(models)
                        self._log_live(f"short_close model={model_name} -> rotate")
                except websockets.InvalidStatus as exc:
                    msg = f"Model ({model_name}) ulanish xatosi: {exc}"
                    self._log_live(f"invalid_status model={model_name} err={exc!r}")
                    self._advance_model(models)
                    if self.on_error:
                        self.on_error(msg)
                    await asyncio.sleep(1.2)
                except Exception as exc:
                    err_low = str(exc).lower()
                    self._log_live(f"ws_exc model={model_name} err={exc!r}")
                    should_rotate = (
                        any(
                            tok in err_low
                            for tok in ("429", "quota", "rate", "resource_exhausted", "1007", "1008", "1011", "thinking")
                        )
                        or not err_low
                        or (time.monotonic() - sess_start) < 8.0
                    )
                    if should_rotate:
                        self._advance_model(models)
                        if self.on_error:
                            next_m = models[min(self._active_model_idx, len(models) - 1)]
                            self.on_error(f"Limit/xato ({model_name}) -> {next_m} ga o'tildi")
                        await asyncio.sleep(0.8)
                    else:
                        if self._awake and not self._stop_event.is_set() and self.on_error:
                            self.on_error(f"Live sessiya uzildi: {exc}")
                        await asyncio.sleep(1.5)
                finally:
                    self._connected_event.clear()
        finally:
            reminder_task.cancel()
            watchdog_task.cancel()

    def _advance_model(self, models: list[str]) -> None:
        if len(models) <= 1:
            return
        self._active_model_idx = (self._active_model_idx + 1) % len(models)
        if self._active_model_idx > 0:
            self._fallback_since = time.monotonic()
        else:
            self._fallback_since = 0.0
        self._session_handle = None

    async def _idle_sleep_watchdog(self) -> None:
        while not self._stop_event.is_set():
            await asyncio.sleep(1.0)
            if self.should_idle_sleep():
                self.sleep(play_chime=True, reason="idle_watchdog")

    def _thinking_config_for(self, model_name: str) -> dict[str, Any] | None:
        low = model_name.lower()
        if "extended-thinking" in low:
            level = (self.config.thinking_level or "HIGH").upper()
            if level not in {"MINIMAL", "LOW", "MEDIUM", "HIGH"}:
                level = "HIGH"
            return {"thinkingLevel": level, "includeThoughts": False}
        if "3.1-flash-live" in low or "2.5-flash-native-audio" in low:
            return {"thinkingBudget": 1024, "includeThoughts": False}
        return None

    def _build_setup_message(self, model_name: str) -> dict[str, Any]:
        full_model = model_name if model_name.startswith("models/") else f"models/{model_name}"
        gen_cfg: dict[str, Any] = {
            "responseModalities": ["AUDIO"],
            "speechConfig": {
                "voiceConfig": {
                    "prebuiltVoiceConfig": {
                        "voiceName": self.config.voice_name,
                    }
                }
            },
        }
        thinking_cfg = self._thinking_config_for(model_name)
        if thinking_cfg:
            gen_cfg["thinkingConfig"] = thinking_cfg

        setup: dict[str, Any] = {
            "model": full_model,
            "generationConfig": gen_cfg,
            "systemInstruction": {
                "parts": [{"text": self.build_system_instruction()}]
            },
            "tools": [
                {"functionDeclarations": self.tools.gemini_function_declarations()}
            ],
            "realtimeInputConfig": {
                "automaticActivityDetection": {
                    "disabled": False,
                    "startOfSpeechSensitivity": "START_SENSITIVITY_LOW",
                    "endOfSpeechSensitivity": "END_SENSITIVITY_LOW",
                    "prefixPaddingMs": 260,
                    "silenceDurationMs": 720,
                }
            },
            "inputAudioTranscription": {},
            "outputAudioTranscription": {},
        }
        if self._session_handle:
            setup["sessionResumption"] = {"handle": self._session_handle}
        return {"setup": setup}

    async def _run_session(self, model_name: str) -> None:
        self._out_queue = asyncio.Queue(maxsize=250)
        url = f"{GEMINI_LIVE_WS_URL}?key={self.config.gemini_api_key}"

        async with websockets.connect(url, max_size=16 * 1024 * 1024, ping_interval=20, ping_timeout=20) as ws:
            self._ws = ws
            await ws.send(json.dumps(self._build_setup_message(model_name)))

            sender = asyncio.create_task(self._sender_loop(ws))
            try:
                async for raw in ws:
                    if self._stop_event.is_set() or not self._awake:
                        break
                    if isinstance(raw, bytes):
                        raw = raw.decode("utf-8", errors="replace")
                    msg = json.loads(raw)
                    await self._handle_server_message(msg)
            finally:
                sender.cancel()
                self._ws = None
                self._connected_event.clear()

    async def _sender_loop(self, ws: Any) -> None:
        assert self._out_queue is not None
        while not self._stop_event.is_set() and self._awake:
            payload = await self._out_queue.get()
            await ws.send(json.dumps(payload))

    async def _handle_server_message(self, msg: dict[str, Any]) -> None:
        if "setupComplete" in msg:
            self._log_live(f"setupComplete model={self._active_model_name} pre_audio={len(self._pre_connect_audio)}")
            self._connected_event.set()
            self.touch_activity()
            self._emit_state("listening" if self._streaming_mic else "standby")
            # Flush speech spoken immediately after wake word while WebSocket was connecting
            while self._pre_connect_audio:
                chunk = self._pre_connect_audio.popleft()
                self._enqueue_payload(self._build_audio_payload(chunk))
            # Flush any typed text queued while waking up
            while self._pending_texts:
                txt = self._pending_texts.pop(0)
                self._emit_state("thinking")
                self._enqueue_payload(
                    {
                        "clientContent": {
                            "turns": [{"role": "user", "parts": [{"text": txt}]}],
                            "turnComplete": True,
                        }
                    }
                )
            return

        resumption = msg.get("sessionResumptionUpdate")
        if isinstance(resumption, dict):
            new_handle = resumption.get("newHandle") or resumption.get("new_handle")
            if new_handle:
                self._session_handle = new_handle

        if "goAway" in msg:
            await self._close_ws()
            return

        tool_call = msg.get("toolCall")
        if isinstance(tool_call, dict):
            calls = tool_call.get("functionCalls") or []
            if calls:
                self.touch_activity()
                asyncio.create_task(self._execute_tool_calls(calls))

        server_content = msg.get("serverContent") or {}
        if server_content.get("interrupted"):
            self.audio.clear_output()
            self._flush_ai_buffer()
            self._emit_state("listening" if self._streaming_mic else "standby")

        in_tr = server_content.get("inputTranscription") or msg.get("inputTranscription")
        if isinstance(in_tr, dict) and in_tr.get("text"):
            self.touch_activity()
            self._user_buf += in_tr["text"]
            if self.on_transcript:
                self.on_transcript("user", self._user_buf.strip(), True)

        out_tr = server_content.get("outputTranscription") or msg.get("outputTranscription")
        if isinstance(out_tr, dict) and out_tr.get("text"):
            self.touch_activity()
            self._flush_user_buffer()
            self._ai_buf += out_tr["text"]
            if self.on_transcript:
                self.on_transcript("assistant", self._ai_buf.strip(), True)

        model_turn = server_content.get("modelTurn")
        if isinstance(model_turn, dict):
            self.touch_activity()
            self._flush_user_buffer()
            for part in model_turn.get("parts") or []:
                inline = part.get("inlineData")
                if isinstance(inline, dict) and inline.get("data"):
                    pcm = base64.b64decode(inline["data"])
                    self._emit_state("speaking")
                    self.audio.play_pcm(pcm)
                if part.get("text") and not part.get("thought"):
                    if not self._ai_buf:
                        self._ai_buf += part["text"]
                        if self.on_transcript:
                            self.on_transcript("assistant", self._ai_buf.strip(), True)

        if server_content.get("turnComplete"):
            self.touch_activity()
            self._flush_user_buffer()
            self._flush_ai_buffer()
            if self._awake and self.is_connected:
                self._emit_state("listening" if self._streaming_mic else "standby")

    def _flush_user_buffer(self) -> None:
        text = self._user_buf.strip()
        if text:
            self.memory.log_turn("user", text)
            if self.on_transcript:
                self.on_transcript("user", text, False)
            self._user_buf = ""

    def _flush_ai_buffer(self) -> None:
        text = self._ai_buf.strip()
        if text:
            self.memory.log_turn("assistant", text)
            if self.on_transcript:
                self.on_transcript("assistant", text, False)
            self._ai_buf = ""

    async def _execute_tool_calls(self, calls: list[dict[str, Any]]) -> None:
        self._emit_state("thinking")
        responses: list[dict[str, Any]] = []
        pending_images: list[tuple[bytes, str]] = []

        for call in calls:
            fn_name = call.get("name", "")
            fn_id = call.get("id", "")
            fn_args = call.get("args") or {}

            if self.on_tool_status:
                self.on_tool_status(fn_name, "running")

            outcome = await asyncio.to_thread(self.tools.execute, fn_name, fn_args)
            self._log_live(
                f"tool {fn_name} ok={outcome.payload.get('ok')} args={json.dumps(fn_args, ensure_ascii=False)[:140]}"
            )

            if self.on_tool_status:
                self.on_tool_status(fn_name, "done" if outcome.payload.get("ok") else "error")

            if outcome.image_bytes:
                pending_images.append((outcome.image_bytes, outcome.image_mime))

            responses.append(
                {
                    "id": fn_id,
                    "name": fn_name,
                    "response": {"result": outcome.payload},
                }
            )

        for img_bytes, img_mime in pending_images:
            b64 = base64.b64encode(img_bytes).decode("ascii")
            if self._uses_legacy_media_chunks(self._active_model_name):
                img_payload = {"realtimeInput": {"mediaChunks": [{"mimeType": img_mime, "data": b64}]}}
            else:
                img_payload = {"realtimeInput": {"video": {"mimeType": img_mime, "data": b64}}}
            self._enqueue_payload(img_payload)

        self._enqueue_payload({"toolResponse": {"functionResponses": responses}})

    async def _reminder_loop(self) -> None:
        while not self._stop_event.is_set():
            await asyncio.sleep(2.5)
            due = self.memory.pop_due_reminders()
            if not due:
                continue
            for rem in due:
                self.tools.system.send_notification("Navox Reminder", rem.message)
                if self.config.wake_sound_enabled:
                    self.audio.play_chime(wake=True)
                if not self._awake:
                    self.wake("reminder")
            deadline = time.monotonic() + 7.5
            while not self.is_connected and not self._stop_event.is_set() and time.monotonic() < deadline:
                await asyncio.sleep(0.25)
            if self.is_connected:
                summary = "; ".join(rem.message for rem in due)
                self._enqueue_payload(
                    {
                        "clientContent": {
                            "turns": [
                                {
                                    "role": "user",
                                    "parts": [
                                        {
                                            "text": (
                                                f"[SYSTEM REMINDER TRIGGERED NOW]: Remind the user out loud "
                                                f"concisely about: {summary}"
                                            )
                                        }
                                    ],
                                }
                            ],
                            "turnComplete": True,
                        }
                    }
                )
            cb = getattr(self.tools, "on_reminders_changed", None)
            if cb:
                try:
                    cb()
                except Exception:
                    pass
