"""Main entrypoint for Navox AI Pro (Top-Right Siri HUD, Voiceprint Wake, Timers, Navox Control)."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

_ROOT = str(Path(__file__).resolve().parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from navox.config import NavoxConfig, save_env_value
from navox.core.audio import AudioEngine
from navox.core.focus_coach import (
    FocusCoachEngine,
    parse_vocab_batch_minutes,
    should_suppress_vocab_popup,
)
from navox.core.hotkey_ipc import EvdevHotkeyListener, IpcServer, SingleInstanceLock, send_ipc_command
from navox.core.live_client import NavoxLiveAgent
from navox.core.memory import MemoryEngine
from navox.core.native_bridge import native_available, shutdown_native
from navox.core.screen_stream import LiveScreenStreamer
from navox.core.skills_engine import SkillsEngine
from navox.core.system_profiler import SystemProfiler
from navox.core.timers import TimerManager
from navox.core.voice_trainer import VoiceProfileEngine
from navox.core.wake_word import WakeWordDetector
from navox.tools.registry import ToolRegistry


def _notify(title: str, body: str) -> None:
    if shutil.which("notify-send"):
        subprocess.Popen(["notify-send", "-a", "Navox AI", title, body], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def run_cli(config: NavoxConfig) -> int:
    """Headless terminal mode for testing or SSH usage."""
    profiler = SystemProfiler()
    memory = MemoryEngine(config.db_path)
    timers = TimerManager()
    timers.start()
    skills = SkillsEngine(config.data_dir / "skills")
    config.wake_word_enabled = False

    def confirm_cli(title: str, body: str) -> bool:
        print(f"\n[CONFIRM] {title}\n{body}")
        ans = input("Allow? [y/N]: ").strip().lower()
        return ans in {"y", "yes", "ha"}

    tools = ToolRegistry(
        config=config,
        profiler=profiler,
        memory=memory,
        timers=timers,
        skills=skills,
        confirm_callback=confirm_cli,
        on_tool_event=lambda name, st: print(f"  [tool] {name}: {st}"),
    )
    audio = AudioEngine(
        voice_clarity_dsp=config.voice_clarity_dsp,
        mic_device=config.mic_device,
        on_error=lambda e: print(f"[audio] {e}"),
    )
    agent = NavoxLiveAgent(
        config=config,
        profiler=profiler,
        memory=memory,
        tools=tools,
        audio=audio,
        on_state=lambda s: print(f"[state] {s}"),
        on_transcript=lambda role, txt, partial: None if partial else print(f"{role.upper()}: {txt}"),
        on_error=lambda e: print(f"[error] {e}"),
    )
    audio.on_mic_chunk = agent.on_mic_pcm

    if not config.gemini_api_key:
        print("GEMINI_API_KEY missing in .env")
        return 1

    audio.start()
    agent.start()
    print(f"{config.assistant_name} CLI ready. Type a command or 'quit'.")
    try:
        while True:
            line = input("> ").strip()
            if line.lower() in {"quit", "exit"}:
                break
            if line:
                agent.send_text(line)
    except (KeyboardInterrupt, EOFError):
        pass
    finally:
        timers.stop()
        agent.stop()
        tools.input_ctrl.close()
        memory.close()
    return 0


def run_gui(config: NavoxConfig) -> int:
    """Launch the top-right Apple-Siri-grade dynamic HUD, voiceprint wake engine, timers, and agent."""
    instance_lock = SingleInstanceLock("navox-ai")
    if not instance_lock.acquire():
        send_ipc_command({"action": "wake"})
        return 0

    if os.environ.get("QT_QPA_PLATFORM") not in {"offscreen", "xcb", "wayland"}:
        if os.environ.get("WAYLAND_DISPLAY") and native_available():
            os.environ["QT_QPA_PLATFORM"] = "wayland"
        elif os.environ.get("DISPLAY"):
            os.environ["QT_QPA_PLATFORM"] = "xcb"

    from PySide6.QtCore import QObject, QPoint, Qt, QTimer, Signal
    from PySide6.QtWidgets import QApplication

    from navox.core.app_intents import AppIntentsEngine
    from navox.core.apple_suite import (
        AppleIntelligenceSuite,
        focus_kwin_window_id,
        read_primary_selection,
        replace_in_target_window,
    )
    from navox.core.foundation_api import FoundationApiServer
    from navox.core.notifications import NotificationMonitor
    from navox.ui.focus_studio import FocusGateOverlay
    from navox.ui.hud_window import NavoxHudWindow
    from navox.ui.pomodoro_overlay import PomodoroOverlay
    from navox.ui.screen_aura import ScreenEdgeAuraOverlay
    from navox.ui.selection_popup import (
        ComposePopover,
        SelectionDockPopup,
        WaylandCursorTracker,
        find_atspi_caret_pos,
        resolve_compose_anchor,
    )

    class _MainDispatcher(QObject):
        invoke = Signal(object)

    app = QApplication(sys.argv)
    if os.environ.get("QT_QPA_PLATFORM") != "offscreen":
        app.setStyle("Fusion")
    app.setApplicationName("Navox")
    app.setApplicationDisplayName("Navox AI")
    app.setDesktopFileName("navox-ai")
    app.setQuitOnLastWindowClosed(False)
    dispatcher = _MainDispatcher()
    dispatcher.invoke.connect(lambda fn: fn(), Qt.ConnectionType.QueuedConnection)

    profiler = SystemProfiler()
    memory = MemoryEngine(config.db_path)
    skills = SkillsEngine(config.data_dir / "skills")
    timers = TimerManager()
    app_intents = AppIntentsEngine()
    voice_profile = VoiceProfileEngine(
        config.voiceprint_path,
        verify_speaker=config.speaker_verify_enabled,
        threshold=config.speaker_threshold,
    )

    def index_docs_background() -> None:
        memory.purge_non_document_chunks()
        for d in config.indexed_dirs:
            memory.index_directory(d)

    hud = NavoxHudWindow(
        config=config,
        get_timers_fn=timers.list_timers,
        on_timer_pause=timers.toggle_pause,
        on_timer_cancel=timers.cancel_timer,
        profiler=profiler,
        memory=memory,
        intents=app_intents,
        auto_wake_on_timers=False,
    )
    pomodoro = PomodoroOverlay(get_timers_fn=timers.list_timers)
    sel_popup = SelectionDockPopup()
    coach = FocusCoachEngine(config.db_path)
    vocab_gate = FocusGateOverlay(coach)
    active_focus_timers: dict[int, dict] = {}
    screen_aura = ScreenEdgeAuraOverlay(enabled=config.screen_aura_enabled)
    cursor_tracker = WaylandCursorTracker()
    app.setWindowIcon(hud.tray.icon())

    hud.state_signal.connect(screen_aura.set_state)
    hud.out_level_signal.connect(screen_aura.set_amplitude)
    hud.mic_level_signal.connect(screen_aura.set_amplitude)

    live_streamer_ref: dict[str, LiveScreenStreamer | None] = {"streamer": None}
    wake_detector_ref: dict[str, WakeWordDetector | None] = {"detector": None}
    agent_ref: dict[str, NavoxLiveAgent | None] = {"agent": None}

    def on_live_vision_toggle(enabled: bool) -> None:
        streamer = live_streamer_ref["streamer"]
        if streamer is not None:
            streamer.set_enabled(enabled)

    def on_sleep_requested() -> None:
        ag = agent_ref["agent"]
        if ag is None:
            return

        def _wait_speech_then_sleep() -> None:
            # Let Navox finish speaking its confirmation before sleeping
            deadline = time.monotonic() + 6.0
            time.sleep(0.6)
            while time.monotonic() < deadline and audio.is_playing:
                time.sleep(0.15)
            if ag.is_awake:
                ag.sleep(play_chime=True, reason="tool:go_to_sleep")

        threading.Thread(target=_wait_speech_then_sleep, daemon=True, name="navox-graceful-sleep").start()

    apple_suite = AppleIntelligenceSuite(
        api_key=config.gemini_api_key,
        text_model=config.text_model,
        output_dir=config.data_dir / "generated",
    )
    vocab_gate.apple = apple_suite

    def _on_vocab_batch_done(info: dict) -> None:
        mins = int(info.get("minutes") or 0)
        solved = int(info.get("solved") or 0)
        title = str(info.get("title") or "Vocab Batch")
        streak = int(info.get("streak") or 0)
        _notify("Vocab Batch Complete!", f"{title} ({mins}m • {solved} words) • Streak: {streak}d")
        audio.play_timer_bell()
        hud.rich_card_signal.emit(
            {
                "type": "hero",
                "data": {
                    "category": "VOCAB BATCH COMPLETE",
                    "title": title,
                    "main_value": f"+{mins} min • {solved} words practiced!",
                    "subtitle": f"Current discipline streak: {streak} day(s)",
                },
            }
        )

    vocab_gate.batch_finished.connect(_on_vocab_batch_done)
    def _on_priority_alert(item: dict) -> None:
        hud.rich_card_signal.emit(
            {
                "type": "hero",
                "data": {
                    "category": "PRIORITY ALERT",
                    "title": f"{item.get('app_name', 'Alert')} • Urgent",
                    "main_value": item.get("summary") or item.get("body", ""),
                    "subtitle": (item.get("body") or "")[:140] if item.get("summary") else "",
                },
            }
        )

    notif_monitor = NotificationMonitor(
        config.db_path,
        apple_suite=apple_suite,
        reduce_interruptions=config.reduce_interruptions_enabled,
        on_priority_alert=_on_priority_alert,
    )
    notif_monitor.start()

    tools = ToolRegistry(
        config=config,
        profiler=profiler,
        memory=memory,
        timers=timers,
        skills=skills,
        confirm_callback=hud.ask_confirmation_blocking,
        on_tool_event=lambda name, st: hud.tool_signal.emit(name, st),
        on_rich_card=lambda card: hud.rich_card_signal.emit(card),
        on_live_vision_toggle=on_live_vision_toggle,
        on_sleep_requested=on_sleep_requested,
        on_clear_cards=lambda: hud.clear_cards_signal.emit(),
        on_clear_chat=lambda: hud.clear_chat_signal.emit(),
        on_captions_control=lambda act: hud.captions_control_signal.emit(act),
        notifications=notif_monitor,
        intents=app_intents,
    )

    compose_pop = ComposePopover(
        apple_suite=tools.apple,
        global_cursor_fn=lambda: cursor_tracker.live_cursor_pos,
    )

    def _on_compose_insert(txt: str, wid: str, wcls: str) -> None:
        replace_all = compose_pop._popover_mode == "compose"
        threading.Thread(
            target=lambda: replace_in_target_window(
                txt,
                win_id=wid,
                win_cls=wcls,
                input_ctrl=tools.input_ctrl,
                select_all_first=replace_all,
            ),
            daemon=True,
        ).start()

    def _on_ask_from_popover(src_txt: str, _res_txt: str) -> None:
        hud._focus_grace_until = time.monotonic() + 8.0
        hud.show()
        hud.raise_()
        hud.activateWindow()
        if not agent.is_awake:
            agent.wake("selection", stream_mic=False)
        hud.open_chat_drawer()
        agent.send_text(f"Help with or explain this highlighted text concisely:\n\n{src_txt}")

    compose_pop.insert_requested.connect(_on_compose_insert)
    compose_pop.ask_hud_requested.connect(_on_ask_from_popover)
    compose_pop.cancelled.connect(lambda wid: threading.Thread(target=lambda: focus_kwin_window_id(wid), daemon=True).start())

    foundation_api: FoundationApiServer | None = None
    if config.foundation_api_enabled:
        foundation_api = FoundationApiServer(
            apple_suite=tools.apple,
            memory=memory,
            tools=tools,
            port=config.foundation_api_port,
        )
        foundation_api.start()

    audio = AudioEngine(
        voice_clarity_dsp=config.voice_clarity_dsp,
        mic_device=config.mic_device,
        capture_enabled=config.wake_word_enabled,
        on_output_level=lambda lvl: hud.out_level_signal.emit(lvl),
        on_spectrum=lambda src, bars: hud.spectrum_signal.emit(src, bars),
        on_mic_device_changed=lambda label: hud.mic_device_signal.emit(label),
        on_error=lambda msg: hud.error_signal.emit(msg),
    )

    mic_state = {"enabled": False}

    def on_sleep_change(is_sleeping: bool) -> None:
        det = wake_detector_ref["detector"]
        if det is not None:
            det.set_listening(is_sleeping and config.wake_word_enabled)
        if is_sleeping:
            mic_state["enabled"] = False
            dispatcher.invoke.emit(lambda: hud.set_mic_visual(False))
            audio.set_capture_enabled(config.wake_word_enabled)
            streamer = live_streamer_ref["streamer"]
            if streamer is not None and streamer.is_enabled:
                streamer.set_enabled(False)

    agent = NavoxLiveAgent(
        config=config,
        profiler=profiler,
        memory=memory,
        tools=tools,
        audio=audio,
        on_state=lambda s: hud.state_signal.emit(s),
        on_transcript=lambda role, txt, partial: hud.transcript_signal.emit(role, txt, partial),
        on_tool_status=lambda name, st: hud.tool_signal.emit(name, st),
        on_sleep_change=on_sleep_change,
        on_error=lambda msg: hud.error_signal.emit(msg),
        can_idle_sleep_fn=lambda: (
            (not compose_pop.isVisible())
            and (not sel_popup.isVisible())
            and (not vocab_gate.isVisible())
            and hud.can_idle_sleep()
        ),
    )
    agent_ref["agent"] = agent
    hud.user_activity_signal.connect(lambda: agent.touch_activity(ui=True))
    compose_pop.activity_signal.connect(lambda: agent.touch_activity(ui=True))

    def _launch_focus_calendar() -> None:
        run_sh = Path(config.data_dir).parent / "run.sh"
        if not run_sh.exists():
            run_sh = Path(__file__).resolve().parent.parent / "run.sh"
        if run_sh.exists():
            subprocess.Popen([str(run_sh), "--control", "--focus"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            subprocess.Popen([sys.executable, "-m", "navox.main", "--control", "--focus"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def _start_focus_block(item: dict) -> None:
        title = str(item.get("title") or "Focus").strip()
        mins = max(1, int(item.get("duration_minutes") or 15))
        target = str(item.get("launch_target") or "").strip()
        batch_mins = parse_vocab_batch_minutes(target, mins)
        if batch_mins is not None:
            vocab_gate.show_challenge(allow_ahead=True, continuous=True, batch_minutes=batch_mins)
            _notify("Vocab Batch Started", f"{title} — {max(1, batch_mins)} min focus session.")
            return
        if target.startswith("http"):
            threading.Thread(target=lambda u=target: tools.execute("open_url", {"url": u}), daemon=True).start()
        t_info = timers.create_timer(mins * 60.0, label=f"Focus: {title}")
        tid = int(t_info["id"])
        pomodoro.mark_owned_timer(tid)
        active_focus_timers[tid] = {
            "title": title,
            "duration_minutes": mins,
            "habit_id": item.get("habit_id"),
            "plan_item_id": item.get("id"),
        }
        pomodoro.show_widget(compact=True)
        _notify("Focus Started", f"{title} — {mins} min Pomodoro timer active.")

    def _start_pomodoro_timer(dur_sec: float, lbl: str, is_focus: bool) -> None:
        t_info = timers.create_timer(dur_sec, label=lbl)
        tid = int(t_info["id"])
        pomodoro.mark_owned_timer(tid)
        if is_focus:
            active_focus_timers[tid] = {
                "title": lbl,
                "duration_minutes": max(1, int(round(dur_sec / 60.0))),
                "habit_id": None,
                "plan_item_id": None,
            }

    def _cancel_pomodoro_timer(tid: int) -> None:
        active_focus_timers.pop(int(tid), None)
        timers.cancel_timer(int(tid))

    pomodoro.start_timer_requested.connect(_start_pomodoro_timer)
    pomodoro.pause_timer_requested.connect(timers.toggle_pause)
    pomodoro.adjust_timer_requested.connect(timers.adjust_timer)
    pomodoro.cancel_timer_requested.connect(_cancel_pomodoro_timer)

    def _on_timer_finished(fin: dict) -> None:
        tid = int(fin.get("id") or 0)
        f_meta = active_focus_timers.pop(tid, None)
        owned_pomodoro = tid in pomodoro._pomodoro_owned_ids
        pomodoro._pomodoro_owned_ids.discard(tid)
        label = fin.get("label", "Timer")
        dispatcher.invoke.emit(lambda f=dict(fin): pomodoro.on_timer_completed(f))
        if f_meta is not None:
            rec = coach.record_focus_session(
                title=f_meta["title"],
                duration_minutes=int(f_meta["duration_minutes"]),
                habit_id=f_meta.get("habit_id"),
                plan_item_id=f_meta.get("plan_item_id"),
            )
            _notify("Focus Complete!", f"{f_meta['title']} ({f_meta['duration_minutes']}m) • Streak: {rec['streak']}d")
            audio.play_timer_bell()
            hud.rich_card_signal.emit(
                {
                    "type": "hero",
                    "data": {
                        "category": "FOCUS COMPLETE",
                        "title": f_meta["title"],
                        "main_value": f"+{f_meta['duration_minutes']} min logged!",
                        "subtitle": f"Current discipline streak: {rec['streak']} day(s)",
                    },
                }
            )
            return
        _notify("Pomodoro Timer" if owned_pomodoro else "Navox Timer", f"{label} finished!")
        audio.play_timer_bell()
        if owned_pomodoro:
            return
        if not agent.is_awake:
            agent.wake("timer")
        dispatcher.invoke.emit(
            lambda lbl=label: QTimer.singleShot(
                950,
                lambda: agent.send_text(f"[TIMER FINISHED NOW]: Tell the user concisely that timer '{lbl}' is done."),
            )
        )

    def _dispatch_timer_snapshot(snapshot: list[dict]) -> None:
        hud.timers_changed_signal.emit(snapshot)
        dispatcher.invoke.emit(lambda s=list(snapshot): pomodoro.on_timers_snapshot(s))

    timers.on_timer_changed = _dispatch_timer_snapshot
    timers.on_timer_finished = _on_timer_finished
    timers.start()

    live_streamer = LiveScreenStreamer(
        vision=tools.vision,
        on_frame=lambda jpeg: agent.send_image(jpeg),
        on_status=lambda enabled: hud.live_vision_signal.emit(enabled),
        interval_sec=config.live_vision_interval_sec,
    )
    live_streamer_ref["streamer"] = live_streamer

    def _on_wake_word(phrase: str) -> None:
        hud._focus_grace_until = time.monotonic() + 6.0
        mic_state["enabled"] = True
        dispatcher.invoke.emit(lambda: hud.set_mic_visual(True))
        agent.wake(f"wake:{phrase}", stream_mic=True)

    wake_detector = WakeWordDetector(
        model_path=config.vosk_model_path,
        wake_words=config.wake_words,
        on_wake=_on_wake_word,
        voice_profile=voice_profile,
        silero_vad_path=config.silero_vad_path,
        sherpa_kws_dir=config.sherpa_kws_dir,
    )
    wake_detector_ref["detector"] = wake_detector
    if config.wake_word_enabled and wake_detector.is_available:
        wake_detector.start()
        wake_detector.set_listening(True)
    elif config.wake_word_enabled and not wake_detector.is_available:
        wake_detector.set_listening(False)

    def handle_mic_chunk(pcm: bytes, rms: float) -> None:
        if agent.is_awake:
            hud.mic_level_signal.emit(rms)
            agent.on_mic_pcm(pcm, rms)
        elif config.wake_word_enabled and wake_detector.is_available:
            wake_detector.feed_pcm(pcm)

    audio.on_mic_chunk = handle_mic_chunk

    def toggle_mic() -> None:
        if not agent.is_awake:
            mic_state["enabled"] = True
            hud.set_mic_visual(True)
            agent.wake("mic_button", stream_mic=True)
            if config.wake_sound_enabled:
                audio.play_chime(wake=True)
            return
        mic_state["enabled"] = not agent._streaming_mic
        agent.set_mic_streaming(mic_state["enabled"])
        hud.set_mic_visual(mic_state["enabled"])
        if mic_state["enabled"] and config.wake_sound_enabled:
            audio.play_chime(wake=True)

    def toggle_live_vision() -> None:
        if not agent.is_awake:
            agent.wake("vision")
        live_streamer.set_enabled(not live_streamer.is_enabled)

    def capture_and_analyze_screen() -> None:
        if not agent.is_awake:
            agent.wake("snapshot")

        def _worker() -> None:
            hud.tool_signal.emit("capture_screen", "running")
            outcome = tools.execute("capture_screen", {})
            hud.tool_signal.emit("capture_screen", "done" if outcome.payload.get("ok") else "error")
            if outcome.image_bytes:
                agent.send_image(
                    outcome.image_bytes,
                    "Here is my current screen. Briefly explain what you see and how you can help.",
                )
            else:
                hud.error_signal.emit(outcome.payload.get("error", "Screen capture failed"))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_spotlight_action(atype: str, payload: str) -> None:
        if atype == "launch_app":
            threading.Thread(target=lambda: tools.execute("open_application", {"app_name": payload}), daemon=True).start()
            agent.sleep(play_chime=True, reason="spotlight_launch")
        elif atype == "open_path":
            threading.Thread(target=lambda: tools.execute("open_path", {"path": payload}), daemon=True).start()
            agent.sleep(play_chime=True, reason="spotlight_open_path")
        elif atype in {"dnd_on", "dnd_off"}:
            enabled = atype == "dnd_on"
            threading.Thread(target=lambda: tools.execute("set_do_not_disturb", {"enabled": enabled}), daemon=True).start()
        elif atype == "clock_card":
            tools.execute("get_current_time", {"city_or_timezone": payload})
        elif atype == "telemetry_card":
            tools.execute("get_system_status", {})
        elif atype == "open_control":
            hud._launch_control_center()
        elif atype == "clear_results":
            hud.clear_rich_cards()
        elif atype == "writing_tools_open":
            hud.open_writing_tools()
        elif atype == "writing_tool":
            mode, _, txt = payload.partition("::")
            threading.Thread(
                target=lambda m=mode or "proofread", t=txt: tools.execute("writing_tool", {"text": t, "mode": m}),
                daemon=True,
            ).start()
        elif atype == "notifications":
            hud._focus_grace_until = time.monotonic() + 8.0
            threading.Thread(
                target=lambda: tools.execute("summarize_notifications", {"limit": 25}),
                daemon=True,
            ).start()
        elif atype == "now_playing":
            hud._focus_grace_until = time.monotonic() + 8.0
            threading.Thread(target=lambda: tools.execute("get_now_playing", {}), daemon=True).start()
        elif atype == "bt_status":
            hud._focus_grace_until = time.monotonic() + 8.0
            threading.Thread(target=lambda: tools.execute("control_bluetooth", {"action": "status"}), daemon=True).start()
        elif atype == "bt_toggle":
            hud._focus_grace_until = time.monotonic() + 8.0
            threading.Thread(
                target=lambda d=payload: tools.execute("control_bluetooth", {"action": "toggle", "device": d}),
                daemon=True,
            ).start()
        elif atype == "wifi_status":
            hud._focus_grace_until = time.monotonic() + 8.0
            threading.Thread(target=lambda: tools.execute("control_wifi", {"action": "list"}), daemon=True).start()
        elif atype == "open_vscode":
            threading.Thread(target=lambda p=payload: tools.execute("open_vscode_project", {"project_name": p}), daemon=True).start()
            agent.sleep(play_chime=True, reason="spotlight_vscode")
        elif atype == "open_url":
            threading.Thread(target=lambda u=payload: tools.execute("open_url", {"url": u}), daemon=True).start()
            agent.sleep(play_chime=True, reason="spotlight_url")
        elif atype == "toggle_aura":
            toggle_aura()
        elif atype == "git_status":
            hud._focus_grace_until = time.monotonic() + 8.0
            threading.Thread(target=lambda: tools.execute("git_project_status", {}), daemon=True).start()
        elif atype == "docker_status":
            hud._focus_grace_until = time.monotonic() + 8.0
            threading.Thread(target=lambda: tools.execute("control_docker", {"action": "status"}), daemon=True).start()
        elif atype == "power_profile":
            hud._focus_grace_until = time.monotonic() + 8.0
            prof = "performance" if "perf" in payload.lower() else ("balanced" if "balanc" in payload.lower() else "power-saver")
            threading.Thread(target=lambda p=prof: tools.execute("control_power_profile", {"profile": p}), daemon=True).start()
        elif atype == "night_toggle":
            hud._focus_grace_until = time.monotonic() + 8.0
            want_on = False if "off" in payload.lower() else True
            threading.Thread(target=lambda en=want_on: tools.execute("set_night_light", {"enabled": en}), daemon=True).start()
        elif atype == "open_notes":
            hud._focus_grace_until = time.monotonic() + 8.0
            threading.Thread(target=lambda: tools.execute("note_action", {"action": "list"}), daemon=True).start()
        elif atype == "save_note":
            hud._focus_grace_until = time.monotonic() + 8.0
            threading.Thread(target=lambda c=payload: tools.execute("note_action", {"action": "create", "title": c[:36], "content": c}), daemon=True).start()
        elif atype == "agenda_card":
            hud._focus_grace_until = time.monotonic() + 8.0
            threading.Thread(target=lambda: tools.execute("get_agenda", {}), daemon=True).start()
        elif atype == "open_focus_calendar":
            _launch_focus_calendar()
        elif atype == "show_pomodoro":
            pomodoro.show_widget(compact=False)
        elif atype == "focus_typingclub":
            _start_focus_block({"title": "TypingClub", "duration_minutes": 15, "launch_target": "https://www.typingclub.com"})
        elif atype == "focus_tryhackme":
            _start_focus_block({"title": "TryHackMe", "duration_minutes": 20, "launch_target": "https://tryhackme.com"})
        elif atype == "trigger_vocab_gate":
            vocab_gate.show_challenge(allow_ahead=True)
        elif atype == "open_telegram":
            threading.Thread(target=lambda: tools.execute("open_telegram", {}), daemon=True).start()
            agent.sleep(play_chime=True, reason="spotlight_telegram")
        elif atype == "lock_screen":
            threading.Thread(target=lambda: tools.execute("lock_screen", {}), daemon=True).start()
        elif atype.startswith("routine::"):
            r_name = atype.split("::", 1)[1]
            hud._focus_grace_until = time.monotonic() + 8.0
            threading.Thread(target=lambda rn=r_name: tools.execute("run_routine", {"routine": rn}), daemon=True).start()
        elif atype == "reduce_interruptions":
            new_ri = not notif_monitor.reduce_interruptions
            notif_monitor.set_reduce_interruptions(new_ri)
            save_env_value("NAVOX_REDUCE_INTERRUPTIONS", "true" if new_ri else "false")
            hud.rich_card_signal.emit(
                {
                    "type": "hero",
                    "data": {
                        "category": "FOCUS FILTER",
                        "title": "Reduce Interruptions",
                        "main_value": "ON (Urgent alerts only)" if new_ri else "OFF",
                    },
                }
            )
        elif atype == "foundation_info":
            url = foundation_api.base_url if foundation_api else f"http://127.0.0.1:{config.foundation_api_port}"
            running = bool(foundation_api and foundation_api.is_running)
            hud.rich_card_signal.emit(
                {
                    "type": "hero",
                    "data": {
                        "category": "FOUNDATION MODELS API",
                        "title": "Local SDK & HTTP Endpoint",
                        "main_value": url if running else "Disabled",
                        "details": [
                            "GET /health",
                            "POST /v1/chat/completions",
                            "POST /v1/writing-tools",
                            "POST /v1/tools/execute",
                        ],
                    },
                }
            )

    def _on_replace_text(txt: str) -> None:
        win_id = cursor_tracker.last_external_win_id
        win_cls = cursor_tracker.last_external_win_cls
        hud.set_sleep_mode(True, animate=False)
        agent.sleep(play_chime=False, reason="replace_in_place")
        threading.Thread(
            target=lambda: replace_in_target_window(
                txt,
                win_id=win_id,
                win_cls=win_cls,
                input_ctrl=tools.input_ctrl,
            ),
            daemon=True,
        ).start()

    def toggle_aura() -> None:
        new_val = not screen_aura.is_aura_enabled
        config.screen_aura_enabled = new_val
        save_env_value("NAVOX_SCREEN_AURA", "true" if new_val else "false")
        screen_aura.set_enabled(new_val, preview=True)
        hud.set_aura_visual(new_val)

    def _open_hud_standby(focus_grace_sec: float = 6.0, focus_input: bool = True) -> None:
        hud._focus_grace_until = time.monotonic() + focus_grace_sec
        hud.set_sleep_mode(False, animate=True)
        hud.show()
        hud.raise_()
        hud.activateWindow()
        if focus_input:
            hud.input_edit.setFocus()
        if agent.is_awake:
            agent.touch_activity()
        else:
            mic_state["enabled"] = False
            hud.set_mic_visual(False)

    def _close_or_sleep_hud(reason: str = "ui_or_focus", play_chime: bool = False) -> None:
        if agent.is_awake:
            agent.sleep(play_chime=play_chime, reason=reason)
        else:
            mic_state["enabled"] = False
            hud.set_mic_visual(False)
            audio.set_capture_enabled(config.wake_word_enabled)
            hud.set_sleep_mode(True, animate=True)

    hud.send_text_requested.connect(agent.send_text)
    hud.spotlight_action_requested.connect(_on_spotlight_action)
    hud.replace_text_requested.connect(_on_replace_text)
    hud.wake_requested.connect(lambda: _open_hud_standby(focus_grace_sec=6.0))
    hud.sleep_requested.connect(lambda: _close_or_sleep_hud(reason="ui_or_focus", play_chime=agent.is_awake))
    hud.power_off_requested.connect(app.quit)
    hud.toggle_mic_requested.connect(toggle_mic)
    hud.toggle_aura_requested.connect(toggle_aura)
    hud.toggle_pomodoro_requested.connect(pomodoro.toggle_visibility)
    hud.toggle_live_vision_requested.connect(toggle_live_vision)
    hud.capture_screen_requested.connect(capture_and_analyze_screen)
    hud.compose_requested.connect(lambda: _open_compose_from_ui())
    QTimer.singleShot(900, hud.ensure_tray_visible)

    def _open_compose_from_ui() -> None:
        hud.set_sleep_mode(True, animate=False)
        agent.sleep(play_chime=False, reason="compose_open")

        def _on_pos(pos) -> None:
            agent._log_live(f"compose_opened src=hud win={cursor_tracker.last_external_win_cls}")
            compose_pop.open_at(
                anchor_pos=pos,
                win_id=cursor_tracker.last_external_win_id,
                win_cls=cursor_tracker.last_external_win_cls,
            )

        cursor_tracker.fetch_cursor_pos(_on_pos)

    def _on_selection_action(mode: str, txt: str) -> None:
        if mode == "open_url":
            import re as _re

            m_u = _re.search(r"(https?://\S+|www\.\S+)", txt)
            target_url = m_u.group(1) if m_u else txt.strip()
            threading.Thread(target=lambda u=target_url: tools.execute("open_url", {"url": u}), daemon=True).start()
            return
        if mode == "compose":
            agent._log_live(f"compose_opened src=pill win={cursor_tracker.last_external_win_cls}")
            compose_pop.open_at(
                anchor_pos=sel_popup._anchor_pos,
                win_id=cursor_tracker.last_external_win_id,
                win_cls=cursor_tracker.last_external_win_cls,
            )
            return
        if mode in {"translate", "summarize", "proofread", "friendly", "professional", "concise", "fix_error"}:
            agent._log_live(f"selection_inline mode={mode} win={cursor_tracker.last_external_win_cls}")
            compose_pop.open_for_selection(
                text=txt,
                mode=mode,
                anchor_pos=sel_popup._anchor_pos,
                win_id=cursor_tracker.last_external_win_id,
                win_cls=cursor_tracker.last_external_win_cls,
            )
            return
        if mode == "compose_clipboard":
            from navox.core.apple_suite import read_selection_or_clipboard

            clip_txt, _src = read_selection_or_clipboard()
            if clip_txt:
                compose_pop.open_for_selection(
                    text=clip_txt,
                    mode="proofread",
                    anchor_pos=sel_popup._anchor_pos,
                    win_id=cursor_tracker.last_external_win_id,
                    win_cls=cursor_tracker.last_external_win_cls,
                )
                return

        hud._focus_grace_until = time.monotonic() + 8.0
        hud.show()
        hud.raise_()
        hud.activateWindow()
        if not agent.is_awake:
            agent.wake("selection", stream_mic=False)
        if mode == "compose_clipboard":
            hud.open_compose_prompt()
            return
        if mode == "compose_ask":
            hud.open_chat_drawer()
            hud.input_edit.setFocus()
            return
        if mode == "ask":
            hud.open_chat_drawer()
            agent.send_text(f"Help with or explain this highlighted text concisely:\n\n{txt}")
        elif mode == "remind":
            hud.open_chat_drawer()
            agent.send_text(f"Create a reminder using set_reminder from this text:\n\n{txt}")
        else:
            threading.Thread(
                target=lambda m=mode, t=txt: tools.execute("writing_tool", {"text": t, "mode": m}),
                daemon=True,
            ).start()

    sel_popup.action_chosen.connect(_on_selection_action)

    last_selection = {"text": "", "shown_at": 0.0}
    sel_reason = {"kind": "drag"}
    compose_state: dict[str, object] = {
        "typing_count": 0,
        "last_shown_at": 0.0,
        "last_key_at": 0.0,
        "dismissed_at": 0.0,
        "dismissed_win": "",
    }
    _COMPOSE_SKIP_CLASSES = {
        "konsole", "kitty", "alacritty", "wezterm", "gnome-terminal", "foot",
        "code", "code-oss", "codium", "cursor", "dolphin", "systemsettings",
        "krunner", "plasmashell", "navox",
    }
    compose_anchor: dict[str, object] = {"pos": None, "win_id": "", "clicked_at": 0.0}
    drag_state: dict[str, object] = {
        "press_pos": None,
        "press_t": 0.0,
        "last_release_t": 0.0,
        "last_release_pos": None,
        "multi_click": False,
        "press_seq": 0,
    }

    def _on_active_window_changed(win_id: str, win_cls: str) -> None:
        compose_state["typing_count"] = 0
        compose_idle_timer.stop()
        cls_low = (win_cls or "").lower()
        if "navox" in cls_low or not sel_popup.isVisible() or sel_popup._hovered:
            return
        if sel_popup._mode_kind == "compose":
            # Ignore intra-app focus/tooltip/popup changes (e.g. Telegram/Electron child surfaces) and respect grace
            ext_cls = (cursor_tracker.last_external_win_cls or "").lower()
            near_ptr = sel_popup.screen_geometry().adjusted(-48, -48, 48, 48).contains(cursor_tracker.live_cursor_pos)
            if (ext_cls and cls_low == ext_cls) or sel_popup.is_within_grace(2.5) or near_ptr:
                return
            agent._log_live(f"compose_badge_hidden reason=win_changed new={cls_low} prev={ext_cls}")
            sel_popup.hide()
            return
        if not sel_popup.is_within_grace(1.2):
            sel_popup.hide()

    cursor_tracker.active_window_changed.connect(_on_active_window_changed)
    QTimer.singleShot(300, cursor_tracker.start_live_bridge)

    def _check_selection_now() -> None:
        if not hud._sleeping and hud.isVisible():
            return
        sel = read_primary_selection()
        if not sel:
            last_selection["text"] = ""
            return
        if not (3 <= len(sel) <= 3000):
            return
        if sel == last_selection["text"]:
            if sel_reason["kind"] == "drag":
                return
            if sel_popup.isVisible() or (time.monotonic() - float(last_selection["shown_at"])) <= 1.2:
                return

        def _on_pos(pos) -> None:
            if (hud.isVisible() and hud.screen_geometry().contains(pos)) or (
                sel_popup.isVisible() and sel_popup.screen_geometry().contains(pos)
            ):
                return
            last_selection["text"] = sel
            last_selection["shown_at"] = time.monotonic()
            sel_popup.show_for_selection(sel, pos)

        cursor_tracker.fetch_cursor_pos(_on_pos)

    sel_check_timer = QTimer()
    sel_check_timer.setSingleShot(True)
    sel_check_timer.setInterval(200)
    sel_check_timer.timeout.connect(_check_selection_now)

    def _check_compose_idle() -> None:
        if sel_popup.isVisible() or compose_pop.isVisible() or (not hud._sleeping and hud.isVisible()):
            return
        now = time.monotonic()
        if int(compose_state["typing_count"]) < 3:
            return
        ext_cls = (cursor_tracker.last_active_win_cls or cursor_tracker.last_external_win_cls or "").strip()
        cls_low = ext_cls.lower()
        if not cls_low or any(sk in cls_low for sk in _COMPOSE_SKIP_CLASSES):
            return
        if cls_low == str(compose_state.get("dismissed_win") or "") and (now - float(compose_state.get("dismissed_at") or 0.0)) < 25.0:
            return
        cooldown_rem = 3.0 - (now - float(compose_state["last_shown_at"]))
        if cooldown_rem > 0.0:
            return
        caret_pos = find_atspi_caret_pos(ext_cls)
        is_prose_app = any(app in cls_low for app in ("telegram", "firefox", "chrome", "chromium", "brave", "kate", "libreoffice", "obsidian", "thunderbird", "slack", "discord"))
        if caret_pos is None and (not is_prose_app or int(compose_state["typing_count"]) < 5):
            return
        compose_state["typing_count"] = 0
        recent_click = (
            compose_anchor["pos"]
            if (now - float(compose_anchor.get("clicked_at") or 0.0)) <= 60.0
            else None
        )

        def _on_pos(pos) -> None:
            if sel_popup.isVisible() or (hud.isVisible() and hud.screen_geometry().contains(pos)):
                return
            win_cls_now = (cursor_tracker.last_active_win_cls or cursor_tracker.last_external_win_cls or "").lower()
            if not win_cls_now or any(sk in win_cls_now for sk in _COMPOSE_SKIP_CLASSES):
                return
            wr = cursor_tracker.last_external_win_rect
            anchor_pos = resolve_compose_anchor(
                caret_pos=caret_pos,
                click_pos=recent_click,  # type: ignore[arg-type]
                click_win_id=str(compose_anchor["win_id"] or ""),
                current_win_id=cursor_tracker.last_active_win_id or cursor_tracker.last_external_win_id,
                win_rect=wr,
                mouse_pos=pos,
                allow_mouse_fallback=False,
            )
            if anchor_pos is None:
                return
            compose_state["last_shown_at"] = time.monotonic()
            compose_state["typing_count"] = 0
            agent._log_live(f"compose_badge_shown x={anchor_pos.x()} y={anchor_pos.y()} win={win_cls_now} caret={caret_pos is not None}")
            sel_popup.show_for_compose(anchor_pos)

        cursor_tracker.fetch_cursor_pos(_on_pos)

    compose_idle_timer = QTimer()
    compose_idle_timer.setSingleShot(True)
    compose_idle_timer.setInterval(450)
    compose_idle_timer.timeout.connect(_check_compose_idle)

    last_hotkey_toggle_at = [0.0]

    def _wake_from_hotkey() -> None:
        def _do() -> None:
            now = time.monotonic()
            if (now - last_hotkey_toggle_at[0]) < 0.70:
                return
            last_hotkey_toggle_at[0] = now
            sel_check_timer.stop()
            compose_idle_timer.stop()
            sel_popup.hide()
            compose_pop.hide()
            if (not hud._sleeping and hud.isVisible()) or agent.is_awake:
                _close_or_sleep_hud(reason="hotkey", play_chime=agent.is_awake)
            else:
                _open_hud_standby(focus_grace_sec=6.0, focus_input=True)

        dispatcher.invoke.emit(_do)

    def _escape_from_hotkey() -> None:
        def _do() -> None:
            sel_check_timer.stop()
            compose_idle_timer.stop()
            if compose_pop.isVisible():
                compose_pop.cancel_close()
                return
            if sel_popup.isVisible():
                sel_popup.hide()
                return
            if (
                not hud._sleeping
                and hud.isVisible()
                and time.monotonic() >= hud._focus_grace_until
            ):
                hud._handle_escape()

        dispatcher.invoke.emit(_do)

    def _mouse_press_from_evdev() -> None:
        def _on_pos(pos, seq: int, clicked_popup_pre: bool) -> None:
            if seq == drag_state["press_seq"]:
                drag_state["press_pos"] = pos
            hit_pad = 48 if sel_popup._mode_kind == "compose" else 36
            clicked_popup = clicked_popup_pre or (
                sel_popup.isVisible()
                and (
                    sel_popup._hovered
                    or sel_popup.screen_geometry().adjusted(-hit_pad, -hit_pad, hit_pad, hit_pad).contains(pos)
                    or sel_popup.screen_geometry().adjusted(-hit_pad, -hit_pad, hit_pad, hit_pad).contains(cursor_tracker.live_cursor_pos)
                    or sel_popup.underMouse()
                )
            )
            cls_low = (cursor_tracker.last_active_win_cls or "").lower()
            if not clicked_popup and "navox" not in cls_low and cursor_tracker.last_active_win_id:
                compose_anchor["pos"] = pos
                compose_anchor["win_id"] = cursor_tracker.last_active_win_id
                compose_anchor["clicked_at"] = time.monotonic()
            grace_s = 2.0 if sel_popup._mode_kind == "compose" else 1.25
            if (
                sel_popup.isVisible()
                and not sel_popup.is_within_grace(grace_s)
                and not clicked_popup
            ):
                if sel_popup._mode_kind == "compose":
                    compose_state["dismissed_at"] = time.monotonic()
                    compose_state["dismissed_win"] = cls_low
                    compose_state["typing_count"] = 0
                    agent._log_live(
                        f"compose_badge_hidden reason=mouse_press click=({pos.x()},{pos.y()}) "
                        f"live=({cursor_tracker.live_cursor_pos.x()},{cursor_tracker.live_cursor_pos.y()}) "
                        f"pill={sel_popup.screen_geometry().getRect()}"
                    )
                sel_popup.hide()

        def _check_press() -> None:
            now = time.monotonic()
            seq = int(drag_state["press_seq"]) + 1
            drag_state["press_seq"] = seq
            drag_state["press_pos"] = None
            drag_state["press_t"] = now
            drag_state["multi_click"] = (now - float(drag_state["last_release_t"])) <= 0.45
            hit_pad = 48 if sel_popup._mode_kind == "compose" else 36
            clicked_popup_pre = sel_popup.isVisible() and (
                sel_popup._hovered
                or sel_popup.underMouse()
                or sel_popup.screen_geometry().adjusted(-hit_pad, -hit_pad, hit_pad, hit_pad).contains(cursor_tracker.live_cursor_pos)
            )
            sel_check_timer.stop()
            compose_idle_timer.stop()
            cursor_tracker.fetch_cursor_pos(lambda p, s=seq, pre=clicked_popup_pre: _on_pos(p, s, pre))

        dispatcher.invoke.emit(_check_press)

    def _mouse_release_from_evdev() -> None:
        import math as _math

        def _on_rel_pos(rel_pos, seq: int) -> None:
            if seq != drag_state["press_seq"]:
                return
            rel_t = time.monotonic()
            p_pos = drag_state["press_pos"]
            last_rel_pos = drag_state["last_release_pos"]
            dist = (
                _math.hypot(rel_pos.x() - p_pos.x(), rel_pos.y() - p_pos.y())
                if p_pos is not None
                else 0.0
            )
            rel_drift = (
                _math.hypot(rel_pos.x() - last_rel_pos.x(), rel_pos.y() - last_rel_pos.y())
                if last_rel_pos is not None
                else 0.0
            )
            is_drag = dist >= 12.0
            is_multi = bool(drag_state["multi_click"]) and dist < 24.0 and rel_drift < 24.0
            drag_state["last_release_t"] = rel_t
            drag_state["last_release_pos"] = rel_pos
            if is_drag or is_multi:
                sel_reason["kind"] = "multi" if is_multi else "drag"
                sel_check_timer.start()

        def _check_release() -> None:
            seq = int(drag_state["press_seq"])
            cursor_tracker.fetch_cursor_pos(lambda p, s=seq: _on_rel_pos(p, s))

        dispatcher.invoke.emit(_check_release)

    def _selection_key_from_evdev() -> None:
        def _do() -> None:
            sel_reason["kind"] = "key"
            sel_check_timer.start()

        dispatcher.invoke.emit(_do)

    last_evdev_key_emit = [0.0]

    def _typing_key_from_evdev() -> None:
        # Fast-path in evdev thread: avoid flooding the Qt event loop on every rapid keystroke.
        now_ev = time.monotonic()
        popup_visible = sel_popup.isVisible()
        hud_visible = (not hud._sleeping) and hud.isVisible()
        if not popup_visible and not hud_visible:
            win_low = (cursor_tracker.last_active_win_cls or "").lower()
            if not win_low or any(sk in win_low for sk in _COMPOSE_SKIP_CLASSES):
                return
            if (now_ev - last_evdev_key_emit[0]) < 0.22:
                return
        last_evdev_key_emit[0] = now_ev

        def _do() -> None:
            now = time.monotonic()
            compose_state["last_key_at"] = now
            if sel_popup.isVisible() and sel_popup._mode_kind == "compose" and not sel_popup.is_expanded:
                if sel_popup.is_within_grace(0.15) or sel_popup._hovered or sel_popup.underMouse():
                    return
                compose_state["typing_count"] = 1
                agent._log_live("compose_badge_hidden reason=resume_typing")
                sel_popup.hide()
                compose_idle_timer.start(450)
                return
            if hud._sleeping or not hud.isVisible():
                compose_state["typing_count"] = int(compose_state["typing_count"]) + 1
                compose_idle_timer.start(900)
            else:
                hud.mark_user_activity(focus_grace_sec=1.0)

        dispatcher.invoke.emit(_do)

    def _any_key_from_evdev() -> None:
        def _do() -> None:
            if not hud._sleeping and hud.isVisible():
                hud.mark_user_activity(focus_grace_sec=0.8)
            if not sel_popup.isVisible() or sel_popup.is_within_grace(0.45):
                return
            # Compose badge stays steady on stray/non-prose keys and only hides once real typing resumes
            if sel_popup._mode_kind == "compose" and not sel_popup.is_expanded:
                return
            near_ptr = (
                sel_popup._hovered
                or sel_popup.underMouse()
                or sel_popup.screen_geometry().adjusted(-40, -40, 40, 40).contains(cursor_tracker.live_cursor_pos)
            )
            if not near_ptr:
                sel_popup.hide()

        dispatcher.invoke.emit(_do)

    def _type_to_siri_from_hotkey() -> None:
        def _do() -> None:
            sel_popup.hide()
            _open_hud_standby(focus_grace_sec=12.0, focus_input=True)

        dispatcher.invoke.emit(_do)

    def _compose_from_hotkey() -> None:
        def _do() -> None:
            sel_check_timer.stop()
            compose_idle_timer.stop()
            sel_popup.hide()

            def _on_pos(pos) -> None:
                caret_pos = find_atspi_caret_pos()
                anchor_pos = resolve_compose_anchor(
                    caret_pos=caret_pos,
                    click_pos=compose_anchor["pos"],  # type: ignore[arg-type]
                    click_win_id=str(compose_anchor["win_id"] or ""),
                    current_win_id=cursor_tracker.last_active_win_id or cursor_tracker.last_external_win_id,
                    win_rect=cursor_tracker.last_external_win_rect,
                    mouse_pos=pos,
                    allow_mouse_fallback=True,
                )
                anchor = anchor_pos or pos
                agent._log_live(f"compose_opened src=hotkey x={anchor.x()} y={anchor.y()} win={cursor_tracker.last_external_win_cls}")
                compose_pop.open_at(
                    anchor_pos=anchor,
                    win_id=cursor_tracker.last_external_win_id,
                    win_cls=cursor_tracker.last_external_win_cls,
                )

            cursor_tracker.fetch_cursor_pos(_on_pos)

        dispatcher.invoke.emit(_do)

    hotkey = EvdevHotkeyListener(
        on_trigger=_wake_from_hotkey,
        debounce_sec=0.65,
        on_escape=_escape_from_hotkey,
        on_mouse_press=_mouse_press_from_evdev,
        on_mouse_release=_mouse_release_from_evdev,
        on_any_key=_any_key_from_evdev,
        on_type_to_siri=_type_to_siri_from_hotkey,
        on_selection_key=_selection_key_from_evdev,
        on_typing_key=_typing_key_from_evdev,
        on_compose_hotkey=_compose_from_hotkey,
    )
    hotkey.start()

    def on_ipc(cmd: dict) -> None:
        action = cmd.get("action", "toggle")
        if action == "ping":
            return
        if action == "shutdown":
            dispatcher.invoke.emit(app.quit)
        elif action == "reload_voice":
            new_cfg = NavoxConfig.load()
            config.preferred_languages = new_cfg.preferred_languages
            config.wake_sound_enabled = new_cfg.wake_sound_enabled
            config.auto_sleep_seconds = new_cfg.auto_sleep_seconds
            config.screen_aura_enabled = new_cfg.screen_aura_enabled
            config.wake_word_enabled = new_cfg.wake_word_enabled
            config.wake_words = new_cfg.wake_words
            agent.config.preferred_languages = new_cfg.preferred_languages
            agent.config.wake_sound_enabled = new_cfg.wake_sound_enabled
            agent.config.auto_sleep_seconds = new_cfg.auto_sleep_seconds
            agent.config.wake_word_enabled = new_cfg.wake_word_enabled
            agent.config.wake_words = new_cfg.wake_words
            voice_profile.verify_speaker = new_cfg.speaker_verify_enabled
            voice_profile.threshold = new_cfg.speaker_threshold
            voice_profile._load()

            def _apply_voice_reload(
                en_aura: bool = new_cfg.screen_aura_enabled,
                en_wake: bool = new_cfg.wake_word_enabled,
                words: list[str] = list(new_cfg.wake_words),
            ) -> None:
                hud.set_aura_visual(en_aura)
                screen_aura.set_enabled(en_aura, preview=False)
                wake_detector.wake_words = [w.strip().lower() for w in words if w.strip()]
                if en_wake and wake_detector.is_available:
                    if not wake_detector._running:
                        wake_detector.start()
                    wake_detector.set_listening(not agent.is_awake)
                else:
                    wake_detector.set_listening(False)
                audio.set_capture_enabled(True if agent._streaming_mic else en_wake)

            dispatcher.invoke.emit(_apply_voice_reload)
        elif action == "toggle":
            dispatcher.invoke.emit(hud.toggle_visibility)
        elif action == "toggle_aura":
            dispatcher.invoke.emit(toggle_aura)
        elif action == "toggle_pomodoro":
            dispatcher.invoke.emit(pomodoro.toggle_visibility)
        elif action == "show_pomodoro":
            dispatcher.invoke.emit(lambda: pomodoro.show_widget(compact=False))
        elif action == "wake":
            def _ipc_wake() -> None:
                now = time.monotonic()
                # Ignore duplicate KDE desktop shortcut launch arriving alongside evdev Alt+Space
                if (now - last_hotkey_toggle_at[0]) < 1.25:
                    return
                _open_hud_standby(focus_grace_sec=6.0, focus_input=True)

            dispatcher.invoke.emit(_ipc_wake)
        elif action == "ask" and cmd.get("text"):
            ask_txt = str(cmd["text"])
            dispatcher.invoke.emit(lambda t=ask_txt: (hud.show(), hud.raise_(), hud.activateWindow(), agent.send_text(t)))
        elif action == "start_focus":
            item = dict(cmd)
            dispatcher.invoke.emit(lambda it=item: _start_focus_block(it))
        elif action == "trigger_vocab_gate":
            cid = cmd.get("card_id")
            cont = bool(cmd.get("continuous", True))
            b_mins = int(cmd.get("batch_minutes") or 0)
            def _open_gate(card_id=cid, is_cont=cont, batch_m=b_mins) -> None:
                c = coach.get_vocab_card_by_id(int(card_id)) if card_id else None
                vocab_gate.show_challenge(allow_ahead=True, card=c, continuous=is_cont, batch_minutes=batch_m)
            dispatcher.invoke.emit(_open_gate)

    ipc = IpcServer(on_command=on_ipc)
    ipc.start()

    # Periodic IELTS Spaced-Repetition Gate: OFF by default (batch-first) & suppressed during Reading/Algorithms/TryHackMe/Focus.
    def _poll_vocab_gate() -> None:
        if not coach.is_vocab_gate_enabled():
            return
        if vocab_gate.isVisible() or compose_pop.isVisible():
            return
        if should_suppress_vocab_popup(
            cursor_tracker.last_active_win_cls or cursor_tracker.last_external_win_cls,
            active_timers=timers.has_active_timers(),
            active_focus_block=bool(active_focus_timers),
        ):
            return
        if not hud._sleeping and hud.isVisible() and not hud.can_idle_sleep():
            return
        if agent.audio.is_playing or agent._last_state in {"speaking", "thinking"}:
            return
        try:
            last_ts = float(coach.get_meta("last_gate_ts", "0") or 0.0)
        except Exception:
            last_ts = 0.0
        interval_sec = coach.vocab_interval_minutes() * 60.0
        if (time.time() - last_ts) < interval_sec:
            return
        if coach.get_due_vocab_card(allow_ahead=False) is not None:
            vocab_gate.show_challenge(allow_ahead=False)

    vocab_gate_timer = QTimer()
    vocab_gate_timer.setInterval(30000)
    vocab_gate_timer.timeout.connect(_poll_vocab_gate)
    vocab_gate_timer.start()

    threading.Thread(target=index_docs_background, daemon=True, name="navox-rag-init").start()

    audio.start()
    agent.start()
    hud.set_mic_visual(False)
    hud.set_sleep_mode(not agent.is_awake, animate=False)

    if not config.gemini_api_key:
        QTimer.singleShot(400, hud._launch_control_center)

    def _cleanup() -> None:
        vocab_gate_timer.stop()
        pomodoro.close()
        vocab_gate.close()
        if foundation_api is not None:
            foundation_api.stop()
        compose_pop.close()
        sel_popup.close()
        screen_aura.close()
        timers.stop()
        notif_monitor.stop()
        live_streamer.stop()
        wake_detector.stop()
        cursor_tracker.stop()
        hotkey.stop()
        ipc.stop()
        agent.stop()
        tools.input_ctrl.close()
        coach.close()
        memory.close()
        shutdown_native()
        instance_lock.release()

    app.aboutToQuit.connect(_cleanup)
    return app.exec()


def main() -> int:
    parser = argparse.ArgumentParser(description="Navox AI Pro — Personal Linux Siri-grade Agent")
    parser.add_argument("--cli", action="store_true", help="Run in headless terminal mode")
    parser.add_argument("--control", action="store_true", help="Open Navox Control Center app")
    parser.add_argument("--focus", action="store_true", help="Open directly on Focus & Smart Calendar tab")
    parser.add_argument("--toggle", action="store_true", help="Toggle running Navox HUD window via IPC")
    parser.add_argument("--wake", action="store_true", help="Show HUD and wake microphone via IPC")
    parser.add_argument("--power-toggle", action="store_true", help="Turn Navox completely OFF if running, or ON if stopped")
    parser.add_argument("--ask", type=str, default="", help="Send a prompt to running Navox via IPC")
    args = parser.parse_args()

    if args.control or args.focus:
        ctrl_lock = SingleInstanceLock("navox-control")
        if not ctrl_lock.acquire():
            return 0
        from navox.ui.control_center import launch_control_center

        try:
            return launch_control_center(NavoxConfig.load(), initial_tab="focus" if args.focus else "")
        finally:
            ctrl_lock.release()

    if args.power_toggle:
        if send_ipc_command({"action": "shutdown"}):
            _notify("Navox AI", "OFF — background mic & assistant stopped.")
            return 0
        _notify("Navox AI", "ON — background assistant started.")

    if args.toggle and send_ipc_command({"action": "toggle"}):
        return 0
    if args.wake and send_ipc_command({"action": "wake"}):
        return 0
    if args.ask and send_ipc_command({"action": "ask", "text": args.ask}):
        return 0

    config = NavoxConfig.load()
    if args.cli:
        return run_cli(config)
    return run_gui(config)


if __name__ == "__main__":
    raise SystemExit(main())
