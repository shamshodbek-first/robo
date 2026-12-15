"""Comprehensive unit & integration tests for Navox AI Pro."""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path

from navox.config import NavoxConfig, save_env_value
from navox.core.audio import (
    AudioEngine,
    VoiceClarityFilter,
    compute_rms,
    compute_spectrum,
    select_preferred_source,
    synthesize_chime,
    synthesize_timer_bell,
)
from navox.core.hotkey_ipc import IpcServer, SingleInstanceLock, send_ipc_command
from navox.core.live_client import NavoxLiveAgent
from navox.core.memory import MemoryEngine
from navox.core.screen_stream import LiveScreenStreamer
from navox.core.skills_engine import SkillsEngine
from navox.core.system_profiler import SystemProfiler
from navox.core.timers import TimerManager
from navox.core.voice_trainer import VoiceProfileEngine
from navox.core.wake_word import WakeWordDetector
from navox.tools.input_control import WaylandInputController, generate_human_curve
from navox.tools.registry import ToolRegistry
from navox.tools.safety import assess_shell_command


class NavoxProTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.config = NavoxConfig(
            gemini_api_key="test-key",
            assistant_name="Navox",
            user_name="Shamshodbek",
            wake_word_enabled=True,
            data_dir=self.tmp_dir / "data",
            indexed_dirs=[self.tmp_dir / "docs"],
        )
        (self.tmp_dir / "docs").mkdir(parents=True, exist_ok=True)
        self.memory = MemoryEngine(self.config.db_path)
        self.profiler = SystemProfiler()

    def tearDown(self) -> None:
        self.memory.close()
        self._tmp.cleanup()

    def test_env_save_roundtrip(self) -> None:
        env_path = self.tmp_dir / ".env"
        save_env_value("GEMINI_API_KEY", "AIza_DummyTest123", env_path=env_path)
        save_env_value("NAVOX_VOICE", "Puck", env_path=env_path)
        text = env_path.read_text(encoding="utf-8")
        self.assertIn("GEMINI_API_KEY=AIza_DummyTest123", text)
        self.assertIn("NAVOX_VOICE=Puck", text)

    def test_system_profiler_snapshot_and_apps(self) -> None:
        snap = self.profiler.get_system_snapshot()
        self.assertIn("os", snap)
        self.assertGreater(snap["ram_total_gb"], 0)
        ctx = self.profiler.build_system_context_summary()
        self.assertIn("LAPTOP PROFILE:", ctx)
        tg = self.profiler.find_app("Telegram")
        if tg is not None:
            self.assertNotIn("--", tg.clean_argv)

    def test_memory_facts_rag_and_reminders(self) -> None:
        self.memory.remember_fact("editor", "VS Code", category="preference")
        self.assertEqual(self.memory.list_facts()[0]["value"], "VS Code")

        note = self.tmp_dir / "docs" / "drone_notes.md"
        note.write_text("Telemetry uses ExpressLRS 2.4GHz and Betaflight PID tuning.", encoding="utf-8")
        stats = self.memory.index_directory(self.tmp_dir / "docs")
        self.assertEqual(stats["indexed_files"], 1)

        res = self.memory.search_memory("ExpressLRS")
        self.assertTrue(res["documents"])

        self.memory.add_reminder("Choy ichish", delay_seconds=0.01)
        time.sleep(0.05)
        due = self.memory.pop_due_reminders()
        self.assertEqual(len(due), 1)
        self.assertEqual(due[0].message, "Choy ichish")

    def test_safety_guard(self) -> None:
        self.assertTrue(assess_shell_command("rm -rf ~/Downloads/test").is_risky)
        self.assertTrue(assess_shell_command("sudo pacman -R firefox").is_risky)
        self.assertFalse(assess_shell_command("ls -la ~/Projects").is_risky)

    def test_voice_clarity_dsp_and_spectrum(self) -> None:
        chime = synthesize_chime()
        bell = synthesize_timer_bell()
        self.assertGreater(compute_rms(chime), 0.01)
        self.assertGreater(compute_rms(bell), 0.01)

        # Verify speaker-echo gating uses raw_rms & playback duration window
        import numpy as np
        captured: list[tuple[bytes, float]] = []
        eng = AudioEngine(on_mic_chunk=lambda b, r: captured.append((b, r)))
        eng._play_until_ts = time.monotonic() + 2.0
        self.assertTrue(eng.is_playing)
        t = np.linspace(0.0, 0.04, 640, endpoint=False)
        quiet_echo = (np.sin(2.0 * np.pi * 300.0 * t) * 800.0).astype(np.int16).tobytes()  # raw_rms ~0.017
        eng._emit_mic(quiet_echo)
        self.assertEqual(captured[-1][1], 0.0)
        loud_barge = (np.sin(2.0 * np.pi * 300.0 * t) * 6000.0).astype(np.int16).tobytes()  # raw_rms ~0.129
        eng._emit_mic(loud_barge)
        self.assertGreater(captured[-1][1], 0.0)
        eng.clear_output()
        self.assertFalse(eng.is_playing)
        # Stationary broadband hum gets suppressed cleanly by spectral noise reduction
        rng = np.random.default_rng(7)
        dsp = VoiceClarityFilter(enabled=True)
        for _ in range(10):
            fan_hum = (rng.normal(0.0, 0.004, 640) * 32767.0).astype(np.int16).tobytes()
            _, r_fan = dsp.process(fan_hum)
        self.assertTrue(dsp._native_dsp.active or dsp._noise_spec is not None)
        self.assertLess(r_fan, 0.04)
        dsp.close()
        bars = compute_spectrum(chime[:1280], bars=24)
        self.assertEqual(len(bars), 24)
        self.assertTrue(any(v > 0.05 for v in bars))

        dsp = VoiceClarityFilter(enabled=True)
        clean_pcm, rms = dsp.process(chime[:1280])
        self.assertEqual(len(clean_pcm), 1280)
        self.assertGreater(rms, 0.01)
        dsp.close()
        eng.stop()

    def test_voiceprint_enrollment_and_adaptation(self) -> None:
        import numpy as np

        t = np.linspace(0, 1.4, int(16000 * 1.4), endpoint=False)
        sig = 0.28 * (np.sin(2 * np.pi * 145 * t) + 0.5 * np.sin(2 * np.pi * 290 * t) + 0.25 * np.sin(2 * np.pi * 435 * t))
        pcm = (sig * 32767.0).astype(np.int16).tobytes()

        vp = VoiceProfileEngine(self.tmp_dir / "voiceprint.npz", threshold=0.60)
        res = vp.enroll_sample(pcm)
        self.assertTrue(res["ok"])
        self.assertEqual(res["samples_count"], 1)
        self.assertGreaterEqual(vp.score_speaker(pcm), 0.95)
        self.assertGreaterEqual(vp.match_wake_template(pcm), 0.95)
        vp.adapt_from_speech(pcm)
        self.assertEqual(vp.stats()["adapt_count"], 1)
        # Different-pitch stranger voice must NOT adapt or drift the owner's voiceprint
        stranger = 0.28 * (np.sin(2 * np.pi * 520 * t) + 0.4 * np.sin(2 * np.pi * 1040 * t))
        stranger_pcm = (stranger * 32767.0).astype(np.int16).tobytes()
        vp.adapt_from_speech(stranger_pcm)
        self.assertEqual(vp.stats()["adapt_count"], 1)
        vp.clear()
        self.assertFalse(vp.is_enrolled)

    def test_usb_microphone_auto_selection(self) -> None:
        builtin = "alsa_input.pci-0000_00_1f.3.analog-stereo"
        usb = "alsa_input.usb-Jieli_USB_Audio-00.mono-fallback"
        bt = "bluez_input.11_22_33_44_55_66.0"

        # Auto prefers USB mic when plugged in
        self.assertEqual(select_preferred_source("auto", [builtin, usb], default_source=builtin), usb)
        # Falls back cleanly when USB unplugged
        self.assertEqual(select_preferred_source("auto", [builtin], default_source=builtin), builtin)
        # Bluetooth preferred over built-in when no USB
        self.assertEqual(select_preferred_source("auto", [builtin, bt], default_source=builtin), bt)
        # Explicit override respected when present
        self.assertEqual(select_preferred_source(builtin, [builtin, usb], default_source=usb), builtin)
        # WebRTC denoised built-in mic preferred over raw built-in when USB/BT absent
        clean = "navox_clean_mic"
        self.assertEqual(select_preferred_source("auto", [builtin, clean], default_source=builtin), clean)

    def test_wake_word_detector_and_phrases(self) -> None:
        woken: list[str] = []
        det = WakeWordDetector(
            model_path=self.config.vosk_model_path,
            wake_words=["hey navox"],
            on_wake=woken.append,
            silero_vad_path=self.config.silero_vad_path,
            sherpa_kws_dir=self.config.sherpa_kws_dir,
        )
        self.assertEqual(det.match_phrase("hey navox open code"), "hey navox")
        self.assertIsNone(det.match_phrase("salom"))
        self.assertIsNone(det.match_phrase("navox"))
        self.assertIsNone(det.match_phrase("hey nora"))
        self.assertIsNone(det.match_phrase("hey cora"))
        self.assertIsNone(det.match_phrase("hey jarvis"))
        self.assertIsNone(det.match_phrase("random background speech"))
        self.assertTrue(det._asr_matches_phrase("HEY NAVARKS"))
        self.assertTrue(det._asr_matches_phrase("HE KNEWKS"))
        self.assertTrue(det._asr_matches_phrase("HEY NO ROCKS"))
        self.assertTrue(det._asr_matches_phrase("SCARLE HEY NO LOOKS"))
        self.assertTrue(det._asr_matches_phrase("IN THE WOOKS"))
        self.assertTrue(det._asr_matches_phrase("AND OUR ROCKS"))
        self.assertTrue(det._asr_matches_phrase("WHEN I ROCKS"))
        self.assertTrue(det._asr_matches_phrase("TRYING A ROOKS"))
        self.assertFalse(det._asr_matches_phrase("HEY NEWS"))
        self.assertFalse(det._asr_matches_phrase("HE LOOKS GOOD"))
        self.assertFalse(det._asr_matches_phrase("THEY KNOW EVERYTHING"))
        self.assertFalse(det._asr_matches_phrase("HEY NORA"))
        self.assertFalse(det._asr_matches_phrase("HEY NEVER"))
        self.assertFalse(det._asr_matches_phrase("AND THE ROCKS"))
        if self.config.sherpa_kws_dir.is_dir() and self.config.silero_vad_path.is_file():
            import wave
            import numpy as np

            self.assertEqual(det.backend, "sherpa-onnx")
            self.assertTrue(det.is_available)
            self.assertIsNone(det.detect_samples(np.zeros(32000, dtype=np.float32)))

            wav_path = self.config.sherpa_kws_dir / "test_wavs/0.wav"
            if wav_path.is_file():
                det_real = WakeWordDetector(
                    model_path=self.config.vosk_model_path,
                    wake_words=["light up"],
                    on_wake=lambda _p: None,
                    silero_vad_path=self.config.silero_vad_path,
                    sherpa_kws_dir=self.config.sherpa_kws_dir,
                )
                with wave.open(str(wav_path), "rb") as wf:
                    pcm = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
                self.assertEqual(det_real.detect_samples(pcm), "light up")

            det.start()
            det.set_listening(True)
            for _ in range(5):
                det.feed_pcm(b"\x00" * 1280)
            time.sleep(0.15)
            det.set_listening(False)
            det.set_listening(True)
            for _ in range(5):
                det.feed_pcm(b"\x00" * 1280)
            time.sleep(0.15)
            self.assertTrue(det._thread is not None and det._thread.is_alive())
            det.stop()

    def test_wayland_input_shortcut_parser_and_screen(self) -> None:
        ctrl = WaylandInputController()
        codes = ctrl.parse_shortcut("ctrl+shift+t")
        self.assertEqual(len(codes), 3)
        res = ctrl.get_screen_resolution()
        self.assertTrue(res["ok"])
        self.assertGreaterEqual(res["width"], 640)
        path = generate_human_curve(100, 100, 900, 600)
        self.assertGreaterEqual(len(path), 12)
        self.assertEqual(path[-1], (900, 600))
        px, py, w, h = ctrl._resolve_xy(500, 500, normalized=True)
        self.assertAlmostEqual(px, w // 2, delta=2)
        self.assertAlmostEqual(py, h // 2, delta=2)
        ctrl.close()

        from PIL import Image, ImageDraw
        from navox.tools.vision_tools import VisionTools, _overlay_coord_grid
        sample_img = Image.new("RGB", (640, 360), (20, 30, 50))
        gridded = _overlay_coord_grid(sample_img, last_click=(320, 180), full_wh=(640, 360), region_bounds=(700, 800, 1000, 1000))
        self.assertEqual(gridded.size, (640, 360))
        vt = VisionTools()
        self.assertTrue(hasattr(vt, "find_text_on_screen"))
        self.assertTrue(hasattr(vt, "screen_luma_thumb"))

    def test_system_deep_search_tool(self) -> None:
        registry = ToolRegistry(self.config, self.profiler, self.memory)
        res = registry.execute("search_system", {"query": "python3"})
        self.assertTrue(res.payload["ok"])
        self.assertTrue(res.payload["binary_in_path"])

    def test_live_screen_diff_helper(self) -> None:
        from PIL import Image
        import io

        buf = io.BytesIO()
        Image.new("RGB", (120, 80), (20, 40, 80)).save(buf, format="JPEG")
        arr = LiveScreenStreamer._thumb_array(buf.getvalue())
        self.assertEqual(arr.shape, (36, 64))

    def test_tool_registry_parity_and_rich_cards(self) -> None:
        cards: list[dict] = []
        toggled: list[bool] = []

        registry = ToolRegistry(
            config=self.config,
            profiler=self.profiler,
            memory=self.memory,
            confirm_callback=lambda _t, _b: False,
            on_rich_card=cards.append,
            on_live_vision_toggle=toggled.append,
            on_clear_cards=lambda: cards.clear(),
        )
        declared = {d["name"] for d in registry.gemini_function_declarations()}
        implemented = set(registry._handlers.keys())
        self.assertEqual(len(declared), 22)
        self.assertTrue(declared.issubset(implemented))
        self.assertIn("device_control", declared)
        self.assertIn("manage_app", declared)
        self.assertIn("utility_card", declared)
        self.assertIn("schedule_action", declared)
        self.assertIn("writing_tool", declared)
        self.assertIn("summarize_notifications", declared)
        self.assertIn("click_text", declared)
        self.assertNotIn("visual_intelligence", declared)
        self.assertNotIn("generate_image", declared)
        self.assertNotIn("emoji_background", declared)
        self.assertNotIn("write_note_file", declared)
        self.assertNotIn("list_timers", declared)
        self.assertNotIn("list_reminders", declared)
        self.assertNotIn("git_project_status", declared)
        self.assertNotIn("control_docker", declared)
        self.assertNotIn("learn_skill", declared)

        clk = registry.execute("get_current_time", {"city_or_timezone": "Tashkent"})
        self.assertTrue(clk.payload["ok"])
        self.assertEqual(cards[-1]["type"], "clock")

        fx = registry.execute("convert_currency", {"amount": 100, "from_currency": "USD", "to_currency": "UZS"})
        self.assertTrue(fx.payload["ok"])
        self.assertEqual(cards[-1]["type"], "hero")

        info = registry.execute("show_info_card", {"title": "Shortcut", "main_value": "Alt+Space", "category": "Tip"})
        self.assertTrue(info.payload["ok"])
        self.assertEqual(cards[-1]["type"], "hero")

        clr = registry.execute("clear_results", {})
        self.assertTrue(clr.payload["ok"])
        self.assertEqual(cards, [])

        st = registry.execute("get_system_status", {})
        self.assertTrue(st.payload["ok"])
        self.assertEqual(cards[-1]["type"], "telemetry")

        lv = registry.execute("toggle_live_vision", {"enabled": True})
        self.assertTrue(lv.payload["ok"])
        self.assertEqual(toggled, [True])

        risky = registry.execute("run_shell_command", {"command": "rm -rf /tmp/fake"})
        self.assertTrue(risky.payload.get("cancelled"))

    def test_infinity_skills_and_python_runner(self) -> None:
        skills = SkillsEngine(self.tmp_dir / "skills")
        registry = ToolRegistry(self.config, self.profiler, self.memory, skills=skills)

        py_res = registry.execute("run_python_code", {"code": "print(6 * 7)"})
        self.assertTrue(py_res.payload["ok"])
        self.assertEqual(py_res.payload["stdout"], "42")

        learned = registry.execute(
            "learn_skill",
            {
                "name": "greet_test",
                "description": "Greets user",
                "code": "import sys; print('SKILL_OK', sys.argv[1])",
                "kind": "python",
            },
        )
        self.assertTrue(learned.payload["ok"])
        run_res = registry.execute("run_skill", {"name": "greet_test", "args_json": '{"x":1}'})
        self.assertTrue(run_res.payload["ok"])
        self.assertIn("SKILL_OK", run_res.payload["stdout"])
        self.assertEqual(skills.list_skills()[0]["uses"], 1)

    def test_live_timer_manager_and_completion(self) -> None:
        finished: list[dict] = []
        tm = TimerManager(on_timer_finished=finished.append)
        tm.start()
        try:
            t = tm.create_timer(duration_seconds=0.25, label="Tea")
            self.assertEqual(len(tm.list_timers()), 1)
            paused = tm.toggle_pause(t["id"])
            self.assertTrue(paused["paused"])
            resumed = tm.toggle_pause(t["id"])
            self.assertFalse(resumed["paused"])
            time.sleep(0.85)
            self.assertEqual(len(finished), 1)
            self.assertEqual(finished[0]["label"], "Tea")
            self.assertEqual(tm.list_timers(), [])
        finally:
            tm.stop()

    def test_live_agent_sleep_wake_and_setup(self) -> None:
        registry = ToolRegistry(self.config, self.profiler, self.memory)
        audio = AudioEngine()
        agent = NavoxLiveAgent(self.config, self.profiler, self.memory, registry, audio)
        self.assertFalse(agent.is_awake)
        agent.wake("test")
        self.assertTrue(agent.is_awake)
        # Smart idle sleep must block when UI reports active typing/cards or recent UI activity
        ui_can_sleep = [False]
        agent.can_idle_sleep_fn = lambda: ui_can_sleep[0]
        agent.config.idle_sleep_seconds = 15
        future = time.monotonic() + 40.0
        self.assertFalse(agent.should_idle_sleep(now=future))
        ui_can_sleep[0] = True
        agent.touch_activity(ui=True)
        self.assertFalse(agent.should_idle_sleep(now=time.monotonic() + 10.0))
        self.assertTrue(agent.should_idle_sleep(now=time.monotonic() + 30.0))
        agent.on_mic_pcm(b"\x10\x00" * 640, 0.05)
        self.assertEqual(len(agent._pre_connect_audio), 1)
        agent.sleep(play_chime=False)
        self.assertFalse(agent.is_awake)
        self.assertEqual(len(agent._pre_connect_audio), 0)

        setup = agent._build_setup_message(self.config.live_model)["setup"]
        self.assertEqual(setup["generationConfig"]["responseModalities"], ["AUDIO"])
        self.assertEqual(
            setup["realtimeInputConfig"]["automaticActivityDetection"]["startOfSpeechSensitivity"],
            "START_SENSITIVITY_LOW",
        )
        self.assertIsNone(agent._thinking_config_for("gemini-3.8-live"))
        self.assertEqual(agent._thinking_config_for("gemini-3.1-flash-live-preview")["thinkingBudget"], 1024)
        self.assertFalse(agent._uses_legacy_media_chunks("gemini-3.8-live"))
        self.assertTrue(agent._uses_legacy_media_chunks("gemini-2.5-flash-native-audio-preview-12-2025"))
        self.assertEqual(len(self.config.live_model_candidates()), 3)

        self.memory.log_turn("user", "안내상")
        self.memory.log_turn("user", "Salom qandaysan")
        sys_prompt = agent.build_system_instruction()
        rules_part = sys_prompt.split("LAPTOP PROFILE:")[0].lower()
        self.assertNotIn("telegram", rules_part)
        self.assertEqual(self.config.preferred_languages, ["en", "uz"])
        self.assertEqual(self.config.preferred_languages_display(), ["English", "Uzbek"])
        self.assertIn("yaxshi aniqlay olmadim", sys_prompt.lower())
        self.assertIn("preferred languages: english, uzbek", sys_prompt.lower())
        self.assertIn("explicitly asks", sys_prompt.lower())
        self.assertNotIn("only english and uzbek exist", sys_prompt.lower())
        self.assertIn("device_control", sys_prompt)
        self.assertIn("Salom qandaysan", sys_prompt)
        self.assertNotIn("안내상", sys_prompt)
        self.assertFalse(self.config.wake_sound_enabled)
        decl_names = {d["name"] for d in setup["tools"][0]["functionDeclarations"]}
        self.assertEqual(len(decl_names), 22)
        self.assertTrue(decl_names.issubset(set(registry._handlers.keys())))
        for expected in (
            "manage_app",
            "device_control",
            "clipboard_notify",
            "media_control",
            "play_media",
            "capture_screen",
            "click_text",
            "mouse_action",
            "keyboard_action",
            "schedule_action",
            "utility_card",
            "web_query",
            "files_action",
            "memory_action",
            "note_action",
            "writing_tool",
            "summarize_notifications",
            "run_routine",
            "go_to_sleep",
        ):
            self.assertIn(expected, decl_names)
            self.assertIn(expected, registry._handlers)
        self.assertNotIn("learn_skill", decl_names)
        self.assertNotIn("dev_tools", decl_names)

        # Verify unified tools dispatch + emit Rich Cards cleanly
        math_out = registry.execute("utility_card", {"kind": "math", "expression": "15% of 800"})
        self.assertEqual(math_out.payload["value"], 120.0)
        stat_out = registry.execute("device_control", {"target": "status"})
        self.assertTrue(stat_out.payload["ok"])

        self.config.developer_mode_enabled = True
        dev_registry = ToolRegistry(self.config, self.profiler, self.memory)
        dev_decls = {d["name"] for d in dev_registry.gemini_function_declarations()}
        self.assertTrue(dev_decls.issubset(set(dev_registry._handlers.keys())))
        self.assertEqual(len(dev_decls), 23)
        self.assertIn("dev_tools", dev_decls)
        self.config.developer_mode_enabled = False

        sample_file = self.tmp_dir / "edit_test.txt"
        sample_file.write_text("hello world\n", encoding="utf-8")
        ed = registry.execute(
            "edit_file_text",
            {"path": str(sample_file), "target_text": "world", "replacement_text": "Navox"},
        )
        self.assertTrue(ed.payload["ok"])
        self.assertEqual(sample_file.read_text(encoding="utf-8"), "hello Navox\n")

    def test_ipc_roundtrip(self) -> None:
        sock = self.tmp_dir / "test.sock"
        received: list[dict] = []
        server = IpcServer(on_command=received.append, sock_path=sock)
        server.start()
        try:
            self.assertTrue(send_ipc_command({"action": "wake"}, sock_path=sock))
            time.sleep(0.1)
            self.assertEqual(received, [{"action": "wake"}])
        finally:
            server.stop()

    def test_single_instance_lock(self) -> None:
        lock1 = SingleInstanceLock("navox-test", lock_dir=self.tmp_dir)
        lock2 = SingleInstanceLock("navox-test", lock_dir=self.tmp_dir)
        self.assertTrue(lock1.acquire())
        self.assertFalse(lock2.acquire())
        lock1.release()
        self.assertTrue(lock2.acquire())
        lock2.release()

    def test_pyside6_pro_hud_offscreen_smoke(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication
        from navox.ui.control_center import NavoxControlWindow
        from navox.ui.hud_window import NavoxHudWindow
        from navox.ui.icons import make_icon
        from navox.ui.selection_popup import SelectionDockPopup

        app = QApplication.instance() or QApplication([])
        from navox.core.spotlight import (
            SpotlightEngine,
            evaluate_math,
            parse_currency_query,
            parse_unit_query,
            resolve_time_query,
        )

        self.assertEqual(evaluate_math("15% of 800")["value"], 120.0)
        self.assertEqual(evaluate_math("25k * 4")["value"], 100000.0)
        fx = parse_currency_query("100$ to uzs")
        self.assertIsNotNone(fx)
        self.assertEqual(fx["from_currency"], "USD")
        self.assertEqual(fx["to_currency"], "UZS")
        self.assertGreater(fx["result"], 500000)
        unit = parse_unit_query("10 km to m")
        self.assertIsNotNone(unit)
        self.assertIn("10 000 m", unit["output"])
        t = resolve_time_query("Tashkent")
        self.assertEqual(t["city"], "Tashkent")
        self.memory.remember_fact("startup_brand", "Navox Pro OS", category="work")
        sp_engine = SpotlightEngine(self.profiler, memory=self.memory)
        sp_items = sp_engine.search("100 USD to UZS")
        self.assertTrue(any(it["kind"] == "currency" for it in sp_items))
        self.assertFalse(any(it["action_type"] == "gen_image" for it in sp_engine.search("imagine neon cat")))
        self.assertTrue(any(it["action_type"] == "writing_tool" for it in sp_engine.search("proofread helllo wrld")))
        self.assertTrue(any(it["badge"] == "Memory" for it in sp_engine.search("Navox Pro")))

        for icon_name in (
            "mic", "mic_off", "eye", "camera", "captions", "search", "clock", "math", "currency", "file", "app", "chat", "moon",
            "power", "timer", "pause", "play", "bolt",
            "settings", "sliders", "waveform", "send", "close", "sparkles", "refresh",
        ):
            self.assertFalse(make_icon(icon_name).isNull())

        ctrl_win = NavoxControlWindow(config=self.config)
        self.assertTrue(ctrl_win.lang_checks["en"].isChecked())
        self.assertTrue(ctrl_win.lang_checks["uz"].isChecked())
        self.assertFalse(ctrl_win.lang_checks["ru"].isChecked())
        ctrl_win.close()
        ctrl_win.deleteLater()

        tm = TimerManager()
        hud = NavoxHudWindow(
            config=self.config,
            get_timers_fn=tm.list_timers,
            on_timer_pause=tm.toggle_pause,
            on_timer_cancel=tm.cancel_timer,
        )
        hud.set_sleep_mode(True, animate=False)
        self.assertTrue(hud._sleeping)
        self.assertFalse(hud.isVisible())

        hud.state_signal.emit("listening")
        app.processEvents()
        self.assertFalse(hud._sleeping)
        self.assertTrue(hud.isVisible())

        # Quick pill idle: losing focus should allow auto-hide once grace passes
        hud._focus_grace_until = 0.0
        self.assertTrue(hud.should_hide_on_focus_loss())
        # Smart sleep protection while typing or within 25s of UI interaction
        ui_acts: list[bool] = []
        hud.user_activity_signal.connect(lambda: ui_acts.append(True))
        hud.input_edit.setText("salom dunyo")
        app.processEvents()
        self.assertFalse(hud.can_idle_sleep())
        self.assertFalse(hud.can_idle_sleep(now=time.monotonic() + 120.0))
        self.assertFalse(hud.should_hide_on_focus_loss())
        self.assertGreaterEqual(len(ui_acts), 1)
        hud.input_edit.clear()
        app.processEvents()
        self.assertFalse(hud.can_idle_sleep(now=time.monotonic() + 10.0))
        self.assertTrue(hud.can_idle_sleep(now=time.monotonic() + 30.0))
        hud._focus_grace_until = 0.0

        # Opening an app grants focus grace so Navox doesn't vanish mid-speech/task
        hud.tool_signal.emit("open_application", "done")
        app.processEvents()
        self.assertFalse(hud.should_hide_on_focus_loss())
        hud._focus_grace_until = 0.0

        # Chat drawer open: losing focus must NOT hide Navox
        hud.toggle_chat_drawer()
        app.processEvents()
        self.assertTrue(hud._chat_open)
        self.assertFalse(hud.should_hide_on_focus_loss())
        hud.toggle_chat_drawer()
        app.processEvents()

        # Captions hidden by default so compact HUD height never jumps on speech; toggling shows/hides cleanly
        self.assertFalse(hud._captions_on)
        self.assertFalse(hud.live_subtitle.isVisible())
        compact_h = hud.height()
        hud.transcript_signal.emit("assistant", "Birinchi uzun matn ham card bo'yini o'zgartirmasligi kerak.", False)
        app.processEvents()
        self.assertEqual(hud.height(), compact_h)
        hud.toggle_captions()
        app.processEvents()
        self.assertTrue(hud._captions_on)
        self.assertTrue(hud.live_subtitle.isVisible())
        hud.toggle_captions()
        app.processEvents()
        self.assertFalse(hud._captions_on)
        self.assertFalse(hud.live_subtitle.isVisible())
        self.assertEqual(hud.height(), compact_h)

        # Speaking/working state: losing focus must NOT hide Navox, and state_badge stays compact
        hud.state_signal.emit("speaking")
        app.processEvents()
        self.assertFalse(hud.should_hide_on_focus_loss())
        self.assertLessEqual(hud.state_badge.height(), 24)
        hud.state_signal.emit("listening")
        app.processEvents()

        # Rich card expansion replaces old results cleanly without clipping, and clear_rich_cards shrinks height
        base_h = hud.height()
        hud.rich_card_signal.emit({"type": "clock", "data": resolve_time_query("Tashkent")})
        hud.rich_card_signal.emit({"type": "hero", "data": {"category": "CURRENCY", "title": "100 USD", "main_value": "1 285 000 UZS"}})
        hud.rich_card_signal.emit({"type": "weather", "data": {"ok": True, "city": "Tashkent", "temp_c": "8", "condition": "Smog"}})
        app.processEvents()
        self.assertEqual(hud.cards_layout.count(), 1)
        self.assertGreaterEqual(hud.cards_scroll.height(), 60)
        self.assertTrue(hud.cards_container.isVisible())
        hud.clear_rich_cards()
        app.processEvents()
        self.assertFalse(hud.cards_container.isVisible())
        self.assertLessEqual(hud.height(), base_h + 24)

        # Spotlight typing keeps top search bar locked in place; send opens chat; 1st Esc returns back
        slept_reqs: list[bool] = []
        hud.sleep_requested.connect(lambda: slept_reqs.append(True))
        top_before = hud.top_bar_host.geometry()
        hud.input_edit.setText("100$ to uzs")
        app.processEvents()
        self.assertTrue(hud.spotlight_drawer.isVisible())
        self.assertEqual(hud.top_bar_host.geometry(), top_before)
        hud.state_signal.emit("listening")
        app.processEvents()
        self.assertEqual(hud.top_bar_host.geometry(), top_before)
        hud._on_submit_text()
        app.processEvents()
        self.assertTrue(hud._chat_open)
        self.assertTrue(hud.chat_drawer.isVisible())
        self.assertIn("Message Navox", hud.input_edit.placeholderText())
        # Typing follow-up message inside Conversation must not re-open Spotlight search
        hud.input_edit.setText("salom qandaysan")
        app.processEvents()
        self.assertFalse(hud.spotlight_drawer.isVisible())
        hud._on_spotlight_enter()
        app.processEvents()
        self.assertEqual(hud.input_edit.text(), "")
        hud._handle_escape()
        app.processEvents()
        self.assertFalse(hud._chat_open)
        self.assertEqual(hud.input_edit.placeholderText(), "Search or ask Navox...")
        self.assertEqual(slept_reqs, [])
        hud.open_writing_tools()
        app.processEvents()
        self.assertTrue(hud.writing_bar.isVisible())
        hud._handle_escape()
        app.processEvents()
        self.assertFalse(hud.writing_bar.isVisible())
        self.assertEqual(slept_reqs, [])
        hud._handle_escape()
        app.processEvents()
        self.assertEqual(len(slept_reqs), 1)

        from navox.core.notifications import NotificationMonitor, parse_dbus_notify_block

        sample_dbus = (
            'method call time=1.0 sender=:1.1 -> destination=:1.2 serial=3 path=/org/freedesktop/Notifications; '
            'interface=org.freedesktop.Notifications; member=Notify\n'
            '   string "Telegram"\n   uint32 0\n   string ""\n   string "Ali"\n   string "Meeting at 15:00"\n'
            '   array [\n      dict entry(\n         string "urgency"\n         variant byte 2\n      )\n   ]\n'
        )
        parsed = parse_dbus_notify_block(sample_dbus)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["app_name"], "Telegram")
        self.assertEqual(parsed["urgency"], 2)

        nm = NotificationMonitor(self.tmp_dir / "notif_test.db")
        self.assertEqual(nm.record_notification("Navox AI", "Self", "Ignore"), -1)
        nm.record_notification(**parsed)
        nm.record_notification("System", "Promo", "Low", urgency=0)
        digest = nm.summarize_priority()
        self.assertTrue(digest["ok"])
        self.assertEqual(digest["count"], 2)
        self.assertTrue(any("Telegram" in h for h in digest["highlights"]))
        nm.stop()

        from navox.core.notifications import classify_urgency
        from navox.core.routines import RoutineEngine

        self.assertEqual(classify_urgency("Telegram", "Your login code is 123456"), "high")
        self.assertEqual(classify_urgency("Shop", "50% discount newsletter", dbus_urgency=0), "low")
        self.assertEqual(classify_urgency("Mail", "Weekly update", dbus_urgency=1), "normal")

        alerts: list[dict] = []
        nm_prio = NotificationMonitor(
            self.tmp_dir / "notif_prio.db",
            reduce_interruptions=True,
            on_priority_alert=lambda item: alerts.append(item),
        )
        nm_prio.record_notification("Telegram", "OTP Verification", "Code 987654")
        nm_prio.record_notification("Store", "Sale promo", "Special offer", urgency=0)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["app_name"], "Telegram")
        self.assertEqual(alerts[0]["priority"], "high")

        class _StubOps:
            def __getattr__(self, _name: str):
                return lambda *args, **kwargs: {"ok": True}

        tm_routine = TimerManager()
        engine = RoutineEngine(system=_StubOps(), intents=_StubOps(), timers=tm_routine, notifications=nm_prio)
        res_study = engine.run_routine("study")
        self.assertTrue(res_study.get("ok"))
        self.assertEqual(res_study.get("routine"), "study")
        self.assertTrue(nm_prio.reduce_interruptions)
        self.assertEqual(len(tm_routine.list_timers()), 1)
        res_normal = engine.run_routine("normal")
        self.assertTrue(res_normal.get("ok"))
        self.assertFalse(nm_prio.reduce_interruptions)
        tm_routine.stop()
        nm_prio.stop()

        replaced: list[str] = []
        from navox.ui.rich_cards import build_spotlight_hero_card
        rc_card = build_spotlight_hero_card(
            {"category": "WRITING TOOLS", "main_value": "Hello!", "replace_text": "Hello!"},
            on_replace=replaced.append,
        )
        self.assertIsNotNone(rc_card)
        rc_card.deleteLater()

        from navox.core.app_intents import AppIntentsEngine

        intents = AppIntentsEngine()
        intents._vscode_cache = (time.monotonic(), [{"name": "navox-ai", "path": "/tmp/navox-ai", "source": "Code - OSS"}])
        intents._browser_cache = (time.monotonic(), [{"title": "GitHub Repo", "url": "https://github.com/test/navox", "source": "Bookmark"}])
        intents._bt_cache = (time.monotonic(), [{"mac": "11:22:33:44:55:66", "name": "AirPods Pro", "connected": True}])
        sp_intents = SpotlightEngine(self.profiler, memory=self.memory, intents=intents)
        self.assertTrue(any(it["action_type"] == "open_vscode" for it in sp_intents.search("navox-ai")))
        self.assertTrue(any(it["action_type"] == "open_url" for it in sp_intents.search("GitHub")))
        self.assertTrue(any(it["action_type"] == "bt_toggle" for it in sp_intents.search("AirPods")))
        self.assertTrue(any(it["action_type"] == "wifi_status" for it in sp_intents.search("wifi")))
        self.assertTrue(any(it["action_type"] == "now_playing" for it in sp_intents.search("spotify")))
        self.assertTrue(any(it["action_type"] == "toggle_aura" for it in sp_intents.search("aura")))
        self.assertTrue(any(it["action_type"] == "save_note" for it in sp_intents.search("note: launch demo")))
        self.assertTrue(any(it["action_type"] == "routine::work" for it in sp_intents.search("work mode")))
        self.assertTrue(any(it["action_type"] == "reduce_interruptions" for it in sp_intents.search("reduce interruptions")))
        compose_hits = sp_intents.search("compose: reply politely")
        self.assertTrue(any(it["action_type"] == "writing_tool" and it["action_payload"] == "compose::reply politely" for it in compose_hits))
        self.assertFalse(any(it["action_type"] == "emoji_bg" for it in sp_intents.search("emoji ✨🔥")))
        self.assertFalse(any(it["action_type"] == "foundation_info" for it in sp_intents.search("foundation")))
        sp_dev = SpotlightEngine(self.profiler, memory=self.memory, intents=intents, developer_mode=True)
        self.assertTrue(any(it["action_type"] == "foundation_info" for it in sp_dev.search("foundation")))
        self.assertTrue(any(it["action_type"] == "git_status" for it in sp_dev.search("git")))

        intents.notes_dir = self.tmp_dir / "notes"
        n_res = intents.note_action(action="create", title="Roadmap", content="Finish Apple suite")
        self.assertTrue(n_res["ok"])
        self.assertTrue(intents.note_action(action="read", title="Roadmap")["ok"])
        self.assertTrue(any(it["badge"] == "Note" for it in sp_intents.search("Roadmap")))

        from navox.core.foundation_api import FoundationApiServer, FoundationClient
        import requests

        f_reg = ToolRegistry(
            config=self.config,
            profiler=self.profiler,
            memory=self.memory,
            timers=tm,
            intents=intents,
        )
        f_srv = FoundationApiServer(apple_suite=f_reg.apple, memory=self.memory, tools=f_reg, port=0)
        self.assertTrue(f_srv.start())
        try:
            health = requests.get(f"{f_srv.base_url}/health", timeout=3.0).json()
            self.assertTrue(health["ok"])
            f_cli = FoundationClient(f_srv.base_url)
            t_res = f_cli.run_tool("get_current_time", {"city_or_timezone": "Tashkent"})
            self.assertTrue(t_res["ok"])
            blocked = requests.post(
                f"{f_srv.base_url}/v1/tools/execute",
                json={"tool": "run_shell_command", "arguments": {"command": "id"}},
                timeout=3.0,
            )
            self.assertEqual(blocked.status_code, 403)
        finally:
            f_srv.stop()

        from navox.ui.screen_aura import ScreenEdgeAuraOverlay

        aura = ScreenEdgeAuraOverlay(enabled=True)
        self.assertTrue(aura.is_aura_enabled)
        self.assertFalse(aura.isVisible())
        self.assertTrue(aura.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
        aura.set_state("speaking")
        aura.set_amplitude(0.75)
        app.processEvents()
        self.assertTrue(aura.isVisible())
        aura.set_enabled(False)
        aura._vis = 0.0
        aura._tick()
        app.processEvents()
        self.assertFalse(aura.isVisible())
        aura._timer.stop()
        aura.close()
        aura.deleteLater()

        # While a timer is active, sleep keeps the HUD pinned & visible!
        t = tm.create_timer(60, "Focus")
        hud.timers_changed_signal.emit(tm.list_timers())
        app.processEvents()
        self.assertTrue(hud._has_active_timers)
        hud.state_signal.emit("sleep")
        app.processEvents()
        self.assertTrue(hud.isVisible())

        # Once timer is cancelled, sleeping hides the HUD again
        tm.cancel_timer(t["id"])
        hud.timers_changed_signal.emit(tm.list_timers())
        app.processEvents()
        self.assertFalse(hud._has_active_timers)
        self.assertFalse(hud.isVisible())

        hud.state_signal.emit("listening")
        app.processEvents()
        hud.spectrum_signal.emit("mic", [0.4] * 24)
        hud.rich_card_signal.emit(
            {
                "type": "sources",
                "query": "Arch Linux",
                "items": [{"title": "Arch Wiki", "url": "https://wiki.archlinux.org", "snippet": "Docs"}],
            }
        )
        hud.rich_card_signal.emit(
            {
                "type": "weather",
                "data": {"city": "Tashkent", "temp_c": "18", "feels_like_c": "17", "humidity_pct": "40", "wind_kmph": "8", "condition": "Clear"},
            }
        )
        app.processEvents()
        self.assertTrue(hud.cards_container.isVisible())

        hud.state_signal.emit("sleep")
        app.processEvents()
        self.assertTrue(hud._sleeping)
        self.assertFalse(hud.isVisible())
        hud.tray.hide()
        from PySide6.QtCore import QPoint, QRect
        from navox.ui.rich_cards import build_spotlight_hero_card
        from navox.ui.selection_popup import detect_selection_context, resolve_compose_anchor

        self.assertEqual(
            resolve_compose_anchor(
                caret_pos=QPoint(410, 290),
                click_pos=QPoint(300, 200),
                click_win_id="w1",
                current_win_id="w1",
                win_rect=QRect(0, 0, 1200, 900),
                mouse_pos=QPoint(1800, 1000),
            ),
            QPoint(410, 290),
        )
        self.assertEqual(
            resolve_compose_anchor(
                caret_pos=None,
                click_pos=QPoint(540, 820),
                click_win_id="w1",
                current_win_id="w1",
                win_rect=QRect(100, 50, 1000, 900),
                mouse_pos=QPoint(1750, 980),
            ),
            QPoint(540, 820),
        )
        self.assertIsNone(
            resolve_compose_anchor(
                caret_pos=None,
                click_pos=QPoint(540, 820),
                click_win_id="w1",
                current_win_id="w2",
                win_rect=QRect(100, 100, 800, 600),
                mouse_pos=QPoint(1800, 950),
                allow_mouse_fallback=False,
            )
        )
        self.assertEqual(
            resolve_compose_anchor(
                caret_pos=None,
                click_pos=QPoint(540, 820),
                click_win_id="w1",
                current_win_id="w2",
                win_rect=QRect(100, 100, 800, 600),
                mouse_pos=QPoint(1800, 950),
                allow_mouse_fallback=True,
            ),
            QPoint(1800, 950),
        )

        self.assertEqual(detect_selection_context("https://example.com/docs"), ("open_url", "Open Link"))
        self.assertEqual(detect_selection_context("Traceback (most recent call last):\nValueError: bad"), ("fix_error", "Explain / Fix"))
        self.assertEqual(detect_selection_context("Ertaga 10:00 meeting"), ("remind", "Add Reminder"))
        self.assertIsNone(detect_selection_context("Just a plain sentence without triggers."))

        sel_pop = SelectionDockPopup()
        picked: list[tuple[str, str]] = []
        sel_pop.action_chosen.connect(lambda m, t: picked.append((m, t)))
        sel_pop.show_for_selection("Test selection text")
        self.assertTrue(sel_pop._smart_btn.isHidden())
        sel_pop.show_for_selection("https://example.com")
        self.assertFalse(sel_pop._smart_btn.isHidden())
        self.assertEqual(sel_pop._smart_btn.text(), "Open Link")

        restored: list[str] = []
        card = build_spotlight_hero_card(
            {
                "category": "WRITING",
                "title": "Rewrite",
                "main_value": "Polished draft",
                "replace_text": "Polished draft",
                "original_text": "Rough draft",
            },
            on_replace=lambda txt: restored.append(txt),
        )
        replace_btns = [b for b in card.findChildren(type(sel_pop._smart_btn)) if b.text() in ("Replace", "Insert")]
        self.assertEqual(len(replace_btns), 1)
        replace_btns[0].click()
        self.assertEqual(replace_btns[0].text(), "Undo")
        replace_btns[0].click()
        self.assertEqual(restored, ["Polished draft", "Rough draft"])
        self.assertEqual(replace_btns[0].text(), "Replace")
        card_ins = build_spotlight_hero_card(
            {
                "category": "WRITING",
                "title": "Compose",
                "main_value": "Composed message",
                "replace_text": "Composed message",
                "original_text": "",
            },
            on_replace=lambda txt: restored.append(txt),
        )
        insert_btns = [b for b in card_ins.findChildren(type(sel_pop._smart_btn)) if b.text() == "Insert"]
        self.assertEqual(len(insert_btns), 1)
        sel_pop.show_for_selection("Test selection text")
        self.assertTrue(sel_pop._smart_btn.isHidden())
        self.assertTrue(sel_pop.isVisible())
        self.assertFalse(sel_pop.is_expanded)
        compact_w = sel_pop.width()
        sel_pop.expand()
        app.processEvents()
        self.assertTrue(sel_pop.is_expanded)
        self.assertGreater(sel_pop.width(), compact_w)
        sel_labels = [b.text() for b in sel_pop._sel_row.findChildren(type(sel_pop._smart_btn)) if b is not sel_pop._smart_btn]
        self.assertEqual(sel_labels, ["Translate", "Summary", "Proofread", "Rewrite", "Ask"])
        sel_pop._trigger("proofread")
        self.assertEqual(picked, [("proofread", "Test selection text")])
        self.assertTrue(sel_pop.is_within_grace(5.0))
        sel_pop.show_for_compose(QPoint(500, 300))
        self.assertTrue(sel_pop.isVisible())
        self.assertEqual(sel_pop._spark_btn.text(), "")
        self.assertEqual(sel_pop._mode_kind, "compose")
        self.assertLessEqual(sel_pop.width(), 38)
        self.assertLessEqual(abs(sel_pop.screen_geometry().center().x() - 500), 2)
        self.assertLessEqual(abs(sel_pop.screen_geometry().center().y() - 300), 2)
        sel_pop.expand()
        app.processEvents()
        self.assertTrue(sel_pop._compose_row.isVisible())
        self.assertTrue(sel_pop._sel_row.isHidden())
        sel_pop._on_spark_clicked()
        self.assertEqual(picked[-1], ("compose", ""))
        sel_pop.close()
        sel_pop.deleteLater()

        self.assertFalse(hasattr(hud, "compose_btn"))

        from navox.core.apple_suite import AppleIntelligenceSuite
        from navox.ui.selection_popup import ComposePopover

        c_pop = ComposePopover(AppleIntelligenceSuite())
        inserted: list[tuple[str, str, str]] = []
        c_pop.insert_requested.connect(lambda txt, wid, cls: inserted.append((txt, wid, cls)))
        c_pop.open_at(QPoint(500, 400), win_id="w1", win_cls="firefox")
        c_pop._set_tone("professional")
        self.assertEqual(c_pop._tone, "professional")
        c_pop._on_generation_done(c_pop._req_seq, {"ok": True, "result": "Salom, yaxshi yetib oldingizmi?"})
        app.processEvents()
        self.assertFalse(c_pop.preview_box.isHidden())
        self.assertFalse(c_pop.result_bar.isHidden())
        c_pop._on_insert()
        self.assertEqual(inserted, [("Salom, yaxshi yetib oldingizmi?", "w1", "firefox")])
        self.assertFalse(c_pop.isVisible())

        # Inline selection result mode: Translate/Summary/Proofread/Rewrite run inline without waking HUD
        from unittest.mock import patch as _patch
        asked_hud: list[tuple[str, str]] = []
        c_pop.ask_hud_requested.connect(lambda src, res: asked_hud.append((src, res)))
        with _patch.object(c_pop.apple, "writing_tool", return_value={"ok": True, "result": "Salom dunyo"}) as mock_wt:
            c_pop.open_for_selection("Hello world", mode="translate", anchor_pos=QPoint(480, 360), win_id="w2", win_cls="telegram")
            app.processEvents()
            self.assertEqual(c_pop._popover_mode, "selection")
            self.assertTrue(c_pop._inp_wrap.isHidden())
            self.assertFalse(c_pop._sel_modes_wrap.isHidden())
            self.assertFalse(c_pop._lang_wrap.isHidden())
            self.assertEqual(c_pop.insert_btn.text(), "Replace")
            c_pop._set_target_lang("Russian")
            self.assertEqual(c_pop._target_lang, "Russian")
            self.assertGreaterEqual(mock_wt.call_count, 1)
            c_pop._on_generation_done(c_pop._req_seq, {"ok": True, "result": "Salom dunyo"})
            app.processEvents()
            self.assertEqual(c_pop.preview_box.toPlainText(), "Salom dunyo")
            c_pop._on_ask_in_hud()
            self.assertEqual(asked_hud, [("Hello world", "Salom dunyo")])
            self.assertFalse(c_pop.isVisible())

        # Verify API-free fast Google Translate (works with api_key="", auto EN<->UZ flip & LRU cache) + fast Gemini proofread
        gt_calls: list[tuple[str, dict]] = []

        class _FakeGtResp:
            status_code = 200

            def __init__(self, payload: list) -> None:
                self._payload = payload

            def json(self) -> list:
                return self._payload

        def _fake_gt_get(url: str, params=None, timeout=None):
            gt_calls.append((url, dict(params or {})))
            q = (params or {}).get("q", "")
            tl = (params or {}).get("tl", "uz")
            if "Salom" in q and tl == "uz":
                return _FakeGtResp([[["Salom", q]], None, "uz"])
            if "Salom" in q and tl == "en":
                return _FakeGtResp([[["Hello", q]], None, "uz"])
            return _FakeGtResp([[["Salom dunyo", q]], None, "en"])

        suite_nokey = AppleIntelligenceSuite(api_key="", preferred_languages=["en", "uz"])
        with _patch.object(suite_nokey._gt_session, "get", side_effect=_fake_gt_get):
            gt_en_uz = suite_nokey.writing_tool(text="Hello world", mode="translate", target_language="")
            self.assertTrue(gt_en_uz["ok"])
            self.assertEqual(gt_en_uz["model"], "google-translate")
            self.assertEqual(gt_en_uz["result"], "Salom dunyo")
            # Second identical call hits instant in-memory LRU cache (still 1 HTTP call)
            gt_cached = suite_nokey.writing_tool(text="Hello world", mode="translate", target_language="")
            self.assertEqual(gt_cached["result"], "Salom dunyo")
            self.assertEqual(len(gt_calls), 1)
            # Uzbek input in auto mode flips to English automatically
            gt_uz_en = suite_nokey.writing_tool(text="Salom do'stim", mode="translate", target_language="auto")
            self.assertTrue(gt_uz_en["ok"])
            self.assertEqual(gt_uz_en["result"], "Hello")

        # Verify fast Gemini writing mode uses zero-thinking budget on Gemini 2.5 Flash
        captured_posts: list[tuple[str, dict]] = []
        class _FakeResp:
            status_code = 200
            ok = True
            text = ""
            def json(self) -> dict:
                return {"candidates": [{"content": {"parts": [{"text": "Hello."}]}}]}

        suite_fast = AppleIntelligenceSuite(api_key="test-key", text_model="gemini-3-flash-preview", preferred_languages=["en", "uz"])
        with _patch("navox.core.apple_suite.requests.post", side_effect=lambda url, json=None, timeout=None: (captured_posts.append((url, json)), _FakeResp())[1]):
            tr_res = suite_fast.writing_tool(text="hello", mode="proofread")
        self.assertTrue(tr_res["ok"])
        self.assertIn("gemini-2.5-flash", captured_posts[0][0])
        self.assertEqual(captured_posts[0][1]["generationConfig"]["thinkingConfig"]["thinkingBudget"], 0)
        # Verify bottom-edge clamping keeps full result visible when opened near bottom, and drag shifts _screen_geo
        c_pop.open_at(QPoint(500, 1060), win_id="w1", win_cls="firefox")
        c_pop._on_generation_done(c_pop._req_seq, {"ok": True, "result": "Line 1\nLine 2\nLine 3\nLine 4"})
        app.processEvents()
        geo = app.primaryScreen().availableGeometry()
        self.assertLessEqual(c_pop._screen_geo.bottom(), geo.bottom())
        before_drag = QPoint(c_pop._screen_geo.topLeft())
        c_pop._move_clamped(before_drag.x() + 40, before_drag.y() - 60)
        self.assertNotEqual(c_pop._screen_geo.topLeft(), before_drag)
        # Verify global-cursor anchored drag moves by exact pointer delta without runaway
        cur_ptr = QPoint(400, 350)
        drag_pop = ComposePopover(AppleIntelligenceSuite(), global_cursor_fn=lambda: QPoint(cur_ptr))
        drag_pop.open_at(QPoint(350, 300), win_id="w1", win_cls="firefox")
        start_tl = QPoint(drag_pop._screen_geo.topLeft())
        drag_pop._drag_start_win = QPoint(start_tl)
        drag_pop._drag_start_ptr = QPoint(cur_ptr)
        cur_ptr = QPoint(360, 395)
        delta = cur_ptr - drag_pop._drag_start_ptr
        drag_pop._move_clamped(drag_pop._drag_start_win.x() + delta.x(), drag_pop._drag_start_win.y() + delta.y())
        self.assertEqual(drag_pop._screen_geo.topLeft(), start_tl + QPoint(-40, 45))
        drag_pop.close()
        drag_pop.deleteLater()

        from unittest.mock import patch
        from navox.core import apple_suite as _apple_mod

        keys_sent: list[str] = []
        class _FakeCtrl:
            def keyboard_press(self, sc: str) -> dict:
                keys_sent.append(sc)
                return {"ok": True}
        with patch.object(_apple_mod, "copy_to_clipboard", return_value=True), patch.object(_apple_mod.time, "sleep", lambda _s: None):
            rep_res = _apple_mod.replace_in_target_window(
                "Yangi matn",
                win_id="",
                win_cls="org.telegram.desktop",
                input_ctrl=_FakeCtrl(),
                select_all_first=True,
            )
        self.assertTrue(rep_res["ok"])
        self.assertEqual(keys_sent, ["ctrl+a", "ctrl+v"])

        c_pop.hide()
        c_pop.close()
        c_pop.deleteLater()

        self.assertFalse(make_icon("pen").isNull())
        hud.set_sleep_mode(False, animate=False)
        hud.open_compose_prompt("salom")
        app.processEvents()
        self.assertTrue(hud.writing_bar.isVisible())
        self.assertTrue(hud._compose_mode)
        self.assertEqual(hud.input_edit.text(), "salom")
        emitted_actions: list[tuple[str, str]] = []
        hud.spotlight_action_requested.connect(lambda a, p: emitted_actions.append((a, p)))
        hud._on_spotlight_enter()
        self.assertIn(("writing_tool", "compose::salom"), emitted_actions)
        self.assertFalse(hud._compose_mode)

        hud._glow_timer.stop()
        hud.orb._timer.stop()
        hud.spectrum._timer.stop()
        hud.timers_widget._ticker.stop()
        hud.close()
        hud.deleteLater()
        app.processEvents()

    def test_wayland_cursor_tracker_queue_and_live_state(self) -> None:
        from PySide6.QtCore import QPoint, QTimer
        from PySide6.QtWidgets import QApplication
        from navox.ui.selection_popup import WaylandCursorTracker

        app = QApplication.instance() or QApplication([])
        tracker = WaylandCursorTracker(register_dbus=False)
        win_events: list[tuple[str, str]] = []
        tracker.active_window_changed.connect(lambda wid, cls: win_events.append((wid, cls)))

        tracker.LiveState(612, 420, "w1", "firefox", 0, 0, 1920, 1080)
        self.assertEqual(tracker.live_cursor_pos, QPoint(612, 420))
        self.assertEqual(tracker.last_external_win_cls, "firefox")
        self.assertEqual(win_events, [("w1", "firefox")])

        # Navox window must not overwrite last_external_win_cls
        tracker.LiveState(1800, 30, "w_navox", "navox-ai", 1600, 0, 300, 90)
        self.assertEqual(tracker.last_active_win_id, "w_navox")
        self.assertEqual(tracker.last_external_win_id, "w1")

        # Concurrent pending requests resolved out-of-order via ReportReq must not drop callbacks
        tracker._registered = True
        class _FakeKWin:
            def isValid(self) -> bool:
                return True
            def call(self, *_args):
                return None

        tracker._kwin = _FakeKWin()  # type: ignore[assignment]
        got: list[tuple[str, int, int]] = []
        tracker.fetch_cursor_pos(lambda p: got.append(("press", p.x(), p.y())))
        tracker.fetch_cursor_pos(lambda p: got.append(("release", p.x(), p.y())))
        ids = sorted(tracker._pending.keys())
        self.assertEqual(len(ids), 2)
        tracker.ReportReq(ids[1], 740, 815, "w1", "firefox", 0, 0, 1920, 1080)
        tracker.ReportReq(ids[0], 710, 810, "w1", "firefox", 0, 0, 1920, 1080)
        self.assertEqual(got, [("release", 740, 815), ("press", 710, 810)])
        tracker.stop()
        app.processEvents()

    def test_native_cpp_core_bridge_and_aec(self) -> None:
        import numpy as np
        from navox.core.native_bridge import NativeVoiceDsp, compute_spectrum24_native, native_available

        self.assertTrue(native_available())
        from navox.core.native_bridge import _get_lib
        self.assertTrue(hasattr(_get_lib(), "navox_ls_set_rounded_blur"))
        dsp = NativeVoiceDsp(sample_rate=16000, enabled=True)
        self.assertTrue(dsp.active)
        t24 = np.linspace(0.0, 0.04, 960, endpoint=False)
        far_pcm = (np.sin(2.0 * np.pi * 440.0 * t24) * 5000.0).astype(np.int16).tobytes()
        dsp.feed_far_pcm24k(far_pcm)

        t16 = np.linspace(0.0, 0.04, 640, endpoint=False)
        near_pcm = (np.sin(2.0 * np.pi * 220.0 * t16) * 4500.0).astype(np.int16).tobytes()
        out = dsp.process_near_pcm16k(near_pcm)
        self.assertIsNotNone(out)
        clean_bytes, rms, spec24, _vd = out  # type: ignore[misc]
        self.assertEqual(len(clean_bytes), len(near_pcm))
        self.assertGreater(rms, 0.01)
        self.assertEqual(len(spec24), 24)
        dsp.clear_far()
        dsp.close()

        spec_only = compute_spectrum24_native(near_pcm)
        self.assertIsNotNone(spec_only)
        self.assertEqual(len(spec_only[0]), 24)  # type: ignore[index]

        # Verify Stage 3 & Stage 4 C++ APIs (ARGB32 Orb/Aura + Desktop Apps Scanner)
        import ctypes
        from PySide6.QtGui import QImage
        from PySide6.QtWidgets import QApplication
        from navox.core.native_bridge import (
            clipboard_get_native,
            clipboard_set_native,
            render_aura_native,
            render_orb_native,
            scan_desktop_apps_native,
        )

        app = QApplication.instance() or QApplication([])
        orb_img = QImage(36, 36, QImage.Format.Format_ARGB32_Premultiplied)
        orb_arr = (ctypes.c_uint8 * orb_img.sizeInBytes()).from_buffer(orb_img.bits())
        self.assertTrue(render_orb_native(36, 36, 0.5, 0.3, False, 0x38BDF8, 0x6366F1, 0x2DD4BF, ctypes.addressof(orb_arr), orb_img.bytesPerLine()))
        aura_img = QImage(200, 120, QImage.Format.Format_ARGB32_Premultiplied)
        aura_arr = (ctypes.c_uint8 * aura_img.sizeInBytes()).from_buffer(aura_img.bits())
        self.assertTrue(render_aura_native(200, 120, 46, 10.0, 0.5, 1.0, 1, 0x38BDF8, 0x6366F1, 0x2DD4BF, ctypes.addressof(aura_arr), aura_img.bytesPerLine()))
        native_apps = scan_desktop_apps_native()
        self.assertIsNotNone(native_apps)
        self.assertTrue(clipboard_set_native("Navox C++ clipboard"))
        self.assertEqual(clipboard_get_native(primary=False), "Navox C++ clipboard")
        app.processEvents()

    def test_idle_timers_paused_captions_clear_chat_and_bt_rfkill(self) -> None:
        from unittest.mock import patch
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication
        from navox.config import NavoxConfig
        from navox.core.app_intents import AppIntentsEngine
        from navox.ui.hud_window import NavoxHudWindow

        app = QApplication.instance() or QApplication([])
        cfg = NavoxConfig.load()
        hud = NavoxHudWindow(config=cfg)
        hud.set_sleep_mode(True, animate=False)
        app.processEvents()

        # When hidden & sleeping with no active timers, zero QTimers may spin
        active_timers = [t for t in hud.findChildren(QTimer) if t.isActive()]
        self.assertEqual(active_timers, [])

        # Captions mode & clear_chat
        hud.set_captions_mode("on")
        self.assertTrue(hud._captions_on)
        hud.set_captions_mode("off")
        self.assertFalse(hud._captions_on)

        hud._append_bubble("user", "salom")
        hud._append_bubble("assistant", "salom!")
        self.assertGreater(hud.chat_layout.count(), 1)
        hud.clear_chat()
        self.assertEqual(hud.chat_layout.count(), 1)  # stretch item only

        # Bluetooth power on unblocks rfkill first
        calls: list[list[str]] = []

        def fake_run(cmd, timeout=4.0):
            calls.append(list(cmd))
            return 0, "", ""

        with patch("navox.core.app_intents._run_cmd", side_effect=fake_run), patch(
            "navox.core.app_intents.shutil.which", return_value="/usr/bin/fake"
        ):
            eng = AppIntentsEngine()
            res = eng.control_bluetooth(action="on")
        self.assertTrue(res["ok"])
        self.assertEqual(calls[0], ["rfkill", "unblock", "bluetooth"])
        self.assertEqual(calls[1], ["bluetoothctl", "power", "on"])

    def test_stage5_native_sys_reminders_youtube_and_tools(self) -> None:
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from PySide6.QtWidgets import QApplication
        from navox.config import NavoxConfig
        from navox.core.app_intents import AppIntentsEngine
        from navox.core.memory import MemoryEngine
        from navox.core.native_bridge import find_files_native, get_telemetry_native, list_processes_native
        from navox.core.system_profiler import SystemProfiler
        from navox.core.timers import TimerManager
        from navox.tools.registry import ToolRegistry
        from navox.tools.system_tools import SystemTools
        from navox.ui.hud_window import NavoxHudWindow

        # 1. C++20 Stage 5 native telemetry, processes & pruned file finder
        tel = get_telemetry_native()
        self.assertIsNotNone(tel)
        self.assertGreater(tel["ram_total_gb"], 0.1)  # type: ignore[index]
        self.assertGreaterEqual(tel["cpu_cores"], 1)  # type: ignore[index]
        procs = list_processes_native(15)
        self.assertIsNotNone(procs)
        self.assertGreater(len(procs), 0)  # type: ignore[arg-type]
        hits = find_files_native("/home/shamshodbek/Projects/navox-ai/navox", "hud_window", max_results=5)
        self.assertTrue(hits and any("hud_window.py" in h["path"] for h in hits))

        # 2. Reminders full lifecycle & natural time parsing
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "test_rem.db"
            mem = MemoryEngine(db)
            ts_rel = mem.parse_due_timestamp(due_at_iso="+15m")
            self.assertGreater(ts_rel, 1000)
            ts_hhmm = mem.parse_due_timestamp(due_at_iso="23:59")
            self.assertGreater(ts_hhmm, 1000)
            ts_utc = mem.parse_due_timestamp(due_at_iso="2030-01-01T10:00:00Z")
            self.assertGreater(ts_utc, 1800000000)

            cfg = NavoxConfig.load()
            tm = TimerManager()
            cards: list[dict] = []
            reg = ToolRegistry(
                config=cfg,
                profiler=SystemProfiler(),
                memory=mem,
                timers=tm,
                on_rich_card=lambda c: cards.append(c),
            )
            r1 = reg.execute("schedule_action", {"action": "set_reminder", "message": "Drink water", "due_at_iso": "+10m"}).payload
            self.assertTrue(r1["ok"])
            rid = r1["id"]
            r_list = reg.execute("schedule_action", {"action": "list_reminders"}).payload
            self.assertEqual(len(r_list["reminders"]), 1)
            r_snz = reg.execute("schedule_action", {"action": "snooze_reminder", "reminder_id": rid, "delay_seconds": 1200, "message": "Drink water now"}).payload
            self.assertTrue(r_snz["ok"])
            self.assertEqual(r_snz["updated"]["message"], "Drink water now")
            r_done = reg.execute("schedule_action", {"action": "complete_reminder", "reminder_id": rid}).payload
            self.assertTrue(r_done["ok"])
            r_del = reg.execute("schedule_action", {"action": "cancel_reminder", "reminder_id": rid}).payload
            self.assertTrue(r_del["ok"])
            self.assertEqual(len(mem.list_reminders(include_triggered=True)), 0)

            # Label-based timer cancellation (without numeric timer_id)
            tm.create_timer(120, "Tea")
            c_res = reg.execute("schedule_action", {"action": "cancel_timer", "label": "tea"}).payload
            self.assertTrue(c_res["ok"])
            self.assertEqual(c_res["count"], 1)

            # Detached 2-capsule HUD: top Search capsule never changes height, bottom panel resizes cleanly
            app = QApplication.instance() or QApplication([])
            hud = NavoxHudWindow(config=cfg, memory=mem)
            hud.state_signal.emit("standby")
            app.processEvents()
            h_empty = hud.height()
            self.assertGreaterEqual(hud._screen_geo.y(), 46)
            self.assertFalse(hud.panel_win.isVisible())
            hud.input_edit.setText("a")
            app.processEvents()
            h_one = hud.height()
            self.assertTrue(hud.panel_win.isVisible())
            panel_h_many = hud.panel_win.height()
            hud.input_edit.setText("agent")
            app.processEvents()
            h_two = hud.height()
            self.assertTrue(hud.panel_win.isVisible())
            panel_h_fewer = hud.panel_win.height()
            self.assertEqual(h_empty, h_one)
            self.assertEqual(h_one, h_two)
            self.assertGreater(panel_h_many, panel_h_fewer)
            hud.input_edit.clear()
            app.processEvents()
            self.assertFalse(hud.panel_win.isVisible())

            hud.rich_card_signal.emit({"type": "reminders", "reminders": [{"id": 1, "message": "Test", "due_at": "2030-01-01 12:00:00", "due_short": "12:00", "remaining_seconds": 300}]})
            app.processEvents()
            self.assertEqual(hud.cards_layout.count(), 1)
            self.assertEqual(hud.height(), h_empty)
            self.assertTrue(hud.panel_win.isVisible())
            hud.state_signal.emit("sleep")
            app.processEvents()
            self.assertFalse(hud.panel_win.isVisible())
            mem.close()

        # 3. YouTube must open youtube.com (never music.youtube.com)
        opened_urls: list[list[str]] = []
        with patch.object(AppIntentsEngine, "_resolve_top_youtube_watch_url", return_value="https://www.youtube.com/watch?v=abc12345678"), patch(
            "navox.core.app_intents.shutil.which", return_value="/usr/bin/xdg-open"
        ), patch("navox.core.app_intents.subprocess.Popen", side_effect=lambda cmd, **_kw: opened_urls.append(cmd)):
            res_yt = AppIntentsEngine().play_media(query="Arch Linux tutorial", app="youtube")
        self.assertTrue(res_yt["ok"])
        self.assertEqual(res_yt["app"], "youtube")
        self.assertIn("youtube.com/watch?v=abc12345678", opened_urls[0][1])

        # 4. SystemTools get volume / brightness reads without mutating
        with patch("navox.tools.system_tools._run_quick", return_value=(0, "Volume: front-left: 42000 /  64% / -11.5 dB", "")), patch(
            "navox.tools.system_tools.shutil.which", return_value="/usr/bin/pactl"
        ):
            v_res = SystemTools(SystemProfiler()).set_volume(action="get")
            self.assertTrue(v_res["ok"])
            self.assertEqual(v_res["volume_percent"], 64)

        # 5. Primary selection falls back to wl-paste when Wayland QClipboard returns empty while unfocused
        from types import SimpleNamespace
        from navox.core.apple_suite import read_primary_selection

        with patch("navox.core.apple_suite.clipboard_get_native", return_value=""), patch(
            "navox.core.apple_suite.shutil.which", return_value="/usr/bin/wl-paste"
        ), patch("navox.core.apple_suite.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout="selected text")):
            self.assertEqual(read_primary_selection(), "selected text")

        # 6. Spotlight question like 'how many 100 in' must NOT match 'in' inside 'writing/playing/reminders'
        from navox.core.spotlight import SpotlightEngine

        sp = SpotlightEngine(profiler=SystemProfiler())
        hits_q = sp.search("how many 100 in", max_items=6)
        self.assertGreaterEqual(len(hits_q), 1)
        self.assertEqual(hits_q[0]["kind"], "ai")
        self.assertFalse(any(h.get("kind") == "command" for h in hits_q))

    def test_focus_calendar_habits_and_vocab_gate(self) -> None:
        from datetime import date, timedelta
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QKeyEvent
        from PySide6.QtWidgets import QApplication
        from navox.core.focus_coach import (
            FocusCoachEngine,
            parse_vocab_batch_minutes,
            should_suppress_vocab_popup,
        )
        from navox.core.spotlight import SpotlightEngine
        from navox.ui.control_center import NavoxControlWindow
        from navox.ui.focus_studio import FocusGateOverlay

        with tempfile.TemporaryDirectory() as tmp:
            coach = FocusCoachEngine(Path(tmp) / "focus.db")
            self.assertFalse(coach.is_vocab_gate_enabled())
            self.assertEqual(parse_vocab_batch_minutes("vocab_batch:10"), 10)
            self.assertEqual(parse_vocab_batch_minutes("https://tryhackme.com"), None)
            self.assertTrue(should_suppress_vocab_popup("firefox"))
            self.assertTrue(should_suppress_vocab_popup("konsole"))
            self.assertTrue(should_suppress_vocab_popup("Code"))
            self.assertTrue(should_suppress_vocab_popup("dolphin", active_timers=True))

            habits = coach.list_habits()
            self.assertGreaterEqual(len(habits), 4)
            typing_habit = next(h for h in habits if h.title == "TypingClub")
            self.assertEqual(typing_habit.target_minutes, 15)
            self.assertTrue(any(h.launch_target == "vocab_batch:10" for h in habits))

            # Record a completed TypingClub 15m session and verify streak & today plan completion
            today_iso = date.today().isoformat()
            rec = coach.record_focus_session("TypingClub", 15, habit_id=typing_habit.id)
            self.assertEqual(rec["streak"], 1)
            today_plan = coach.list_day_plan(today_iso)
            typing_row = next(r for r in today_plan if r["title"] == "TypingClub")
            self.assertTrue(typing_row["done"])

            # Tomorrow auto-planning & custom task addition
            tmrw_iso = (date.today() + timedelta(days=1)).isoformat()
            coach.add_plan_item(today_iso, "Finish TryHackMe Room", duration_minutes=20, time_slot="21:00")
            tmrw_plan = coach.plan_tomorrow(carry_unfinished=True)
            self.assertTrue(any(r["title"] == "Finish TryHackMe Room" for r in tmrw_plan))

            heat = coach.get_month_heatmap(date.today().year, date.today().month)
            self.assertGreaterEqual(heat[date.today().day]["minutes"], 15)

            # Vocabulary deck starts empty until user adds their own words; line-by-line import + US pronunciation
            vstats_init = coach.vocab_stats()
            self.assertEqual(vstats_init["total"], 0)

            imp_res = coach.import_vocab_lines(
                "take\nubiquitous\nserendipity\npragmatic - amaliy",
                apple_suite=None,
                topic="My Deck",
            )
            self.assertTrue(imp_res["ok"])
            self.assertEqual(imp_res["added"], 4)
            take_cards = coach.list_vocab_cards(search="take")
            self.assertEqual(len(take_cards), 1)
            self.assertIn("teyk", take_cards[0]["pronunciation"].lower())
            ser_cards = coach.list_vocab_cards(search="serendipity")
            self.assertEqual(len(ser_cards), 1)
            self.assertEqual(ser_cards[0]["uzbek"], "(tarjima kutilmoqda)")

            # Add full sample card with common collocation so gate tests collocation cue & recall
            coach.add_vocab_card(
                "resilient",
                "chidamli, tez tiklanuvchan",
                meaning_en="able to recover quickly from difficulties",
                example="Resilient systems continue running even when a server fails.",
                collocations="resilient system (chidamli tizim), highly resilient",
                topic="My Deck",
            )
            card = next(c for c in coach.list_vocab_cards(search="resilient") if c["word"] == "resilient")
            ch = coach.build_vocab_challenge(card)
            self.assertIn("______", ch["cloze"])
            self.assertIn("______ system", ch["collocation_cue"])
            self.assertEqual(ch["stage_mode"], "learn")
            self.assertTrue(bool(ch["pronunciation"]))
            chk_col = coach.check_recall_answer(ch, "resilient system")
            self.assertTrue(chk_col["ok"])
            self.assertEqual(chk_col["mode"], "collocation")

            chk_typo = coach.check_recall_answer(ch, ch["word"][:-1] if len(ch["word"]) >= 6 else ch["word"] + "x")
            self.assertFalse(chk_typo["ok"])
            self.assertTrue(chk_typo["almost"])

            chk_sent = coach.check_recall_answer(ch, f"Regular practice makes {ch['word']} skills second nature.")
            self.assertTrue(chk_sent["ok"])
            self.assertEqual(chk_sent["mode"], "sentence")

            # Wrong review comes back in 3 minutes (180s), clean pass scales interval
            r_wrong = coach.review_vocab_card(card["id"], correct=False, attempts=1)
            self.assertEqual(r_wrong["interval_sec"], 180.0)
            r_ok1 = coach.review_vocab_card(card["id"], correct=True, attempts=1)
            self.assertEqual(r_ok1["interval_sec"], 3600.0)
            r_ok2 = coach.review_vocab_card(card["id"], correct=True, attempts=1)
            self.assertEqual(r_ok2["interval_sec"], 86400.0)

            # Weekly overview & plan editing
            week = coach.get_week_overview(today_iso)
            self.assertEqual(len(week), 7)

            # UI: FocusGateOverlay blocks Esc and only closes once solved via active recall
            app = QApplication.instance() or QApplication([])
            gate = FocusGateOverlay(coach)
            solved_cards: list[dict] = []
            gate.solved.connect(lambda d: solved_cards.append(d))
            self.assertTrue(gate.show_challenge(allow_ahead=True))
            self.assertTrue(gate.isVisible())
            target_word = gate._challenge["word"]  # type: ignore[index]
            gate.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier))
            self.assertTrue(gate.isVisible())
            gate.answer_edit.setText("wrongwordxyz")
            gate._submit_typed()
            self.assertTrue(gate.isVisible())
            gate.answer_edit.setText(target_word)
            gate._submit_typed()
            app.processEvents()
            self.assertFalse(gate.isVisible())
            self.assertEqual(len(solved_cards), 1)

            # Continuous Practice loop: stays open & advances to next word until user stops it, plus Pin & Known
            take_card = take_cards[0]
            coach.set_vocab_priority(take_card["id"], 1)
            due_prio = coach.get_due_vocab_card(allow_ahead=False, only_priority=True)
            self.assertIsNotNone(due_prio)
            self.assertEqual(due_prio["word"], "take")

            self.assertTrue(gate.show_challenge(allow_ahead=True, continuous=True, batch_minutes=5))
            self.assertTrue(gate.isVisible())
            self.assertLessEqual(gate.width(), 800)
            self.assertTrue(gate.batch_timer_lbl.isVisible())
            self.assertIn("05:00", gate.batch_timer_lbl.text())
            first_w = gate._challenge["word"]  # type: ignore[index]
            self.assertEqual(first_w, "take")
            gate.answer_edit.setText(first_w)
            gate._submit_typed()
            app.processEvents()
            # Still open on the next word in continuous batch sprint mode!
            self.assertTrue(gate.isVisible())
            self.assertNotEqual(gate._challenge["word"], first_w)  # type: ignore[index]
            gate._mark_current_known()
            app.processEvents()
            # Countdown finishing logs Focus session + emits batch_finished cleanly
            batch_events: list[dict] = []
            gate.batch_finished.connect(lambda d: batch_events.append(d))
            gate._batch_rem_sec = 1
            gate._tick_batch_timer()
            app.processEvents()
            self.assertFalse(gate.isVisible())
            self.assertEqual(len(batch_events), 1)
            self.assertEqual(batch_events[0]["minutes"], 5)

            gate.close()
            gate.deleteLater()

            # UI: PRO ControlCenter Focus Calendar + IELTS Vocab Studio pages
            cfg = NavoxConfig.load()
            cfg.data_dir = Path(tmp)
            cfg.db_path = Path(tmp) / "focus.db"
            ctrl = NavoxControlWindow(cfg, initial_tab="focus")
            self.assertEqual(ctrl.current_page_key, "focus")
            ctrl.focus_tab.new_title_edit.setText("IELTS Essay Task 2")
            ctrl.focus_tab.new_min_spin.setValue(25)
            ctrl.focus_tab._add_plan_or_habit()
            self.assertTrue(any(r["title"] == "IELTS Essay Task 2" for r in coach.list_day_plan(today_iso)))
            ctrl.select_page("vocab")
            self.assertEqual(ctrl.current_page_key, "vocab")
            self.assertFalse(ctrl.vocab_tab.gate_enable_chk.isChecked())
            self.assertEqual(sorted(ctrl.vocab_tab.sprint_buttons.keys()), [5, 10, 15, 20])
            # Responsive layout adapts cleanly on narrow window size
            from PySide6.QtWidgets import QBoxLayout

            ctrl.show()
            ctrl.resize(640, 520)
            app.processEvents()
            ctrl.select_page("focus")
            app.processEvents()
            self.assertLess(ctrl.sidebar.width(), 200)
            self.assertEqual(ctrl.focus_tab._cols.direction(), QBoxLayout.Direction.TopToBottom)
            self.assertTrue(ctrl.focus_tab._kpi_two_row)
            ctrl.select_page("vocab")
            app.processEvents()
            self.assertEqual(ctrl.vocab_tab._cols.direction(), QBoxLayout.Direction.TopToBottom)
            ctrl.close()
            ctrl.deleteLater()

            # Spotlight exposes instant Focus & IELTS commands
            sp = SpotlightEngine(profiler=SystemProfiler())
            self.assertTrue(any(it.get("action_type") == "focus_typingclub" for it in sp.search("typingclub")))
            self.assertTrue(any(it.get("action_type") == "focus_tryhackme" for it in sp.search("tryhackme")))
            self.assertTrue(any(it.get("action_type") == "open_focus_calendar" for it in sp.search("kalendar")))
            self.assertTrue(any(it.get("action_type") == "show_pomodoro" for it in sp.search("pomodoro")))
            self.assertTrue(any(it.get("action_type") == "trigger_vocab_gate" for it in sp.search("ielts vocab")))

            # Standalone PomodoroOverlay: starts preset timers, switches compact/full, handles completion
            from navox.core.timers import TimerManager
            from navox.ui.hud_window import NavoxHudWindow
            from navox.ui.pomodoro_overlay import PomodoroOverlay

            tm_p = TimerManager()
            pomo = PomodoroOverlay(get_timers_fn=tm_p.list_timers)
            started: list[tuple[float, str, bool]] = []
            pomo.start_timer_requested.connect(
                lambda d, lbl, is_f: (started.append((d, lbl, is_f)), tm_p.create_timer(d, label=lbl))
            )
            pomo.pause_timer_requested.connect(tm_p.toggle_pause)
            pomo.cancel_timer_requested.connect(tm_p.cancel_timer)

            pomo.show_widget(compact=True)
            self.assertTrue(pomo.isVisible())
            self.assertEqual(pomo.pill_time_lbl.text(), "25:00")
            pomo.set_compact(False)
            self.assertTrue(pomo.full_box.isVisible())
            self.assertEqual(sorted(pomo.preset_buttons.keys()), ["break", "deep", "focus", "sprint"])

            pomo.start_preset("focus", 25, "Pomodoro Focus")
            app.processEvents()
            self.assertEqual(len(started), 1)
            self.assertEqual(started[0], (1500.0, "Pomodoro Focus", True))
            pomo.refresh()
            self.assertEqual(pomo.phase_badge.text(), "🍅 FOCUS")
            pomo._on_primary_action()
            pomo.refresh()
            self.assertEqual(pomo.phase_badge.text(), "⏸ PAUSED")
            pomo._on_stop()
            pomo.refresh()
            pomo.on_timer_completed({"id": 1, "label": "Pomodoro Focus"})
            self.assertEqual(pomo._completed_cycles, 1)
            self.assertIn("🍅", pomo.cycle_dots_lbl.text())
            self.assertEqual(pomo._selected_kind, "break")

            # HUD with auto_wake_on_timers=False keeps timers visible inside Spotlight when open, without waking/pinning
            quiet_hud = NavoxHudWindow(config=cfg, get_timers_fn=tm_p.list_timers, auto_wake_on_timers=False)
            quiet_hud.set_sleep_mode(True, animate=False)
            t_bg = tm_p.create_timer(300, "Pomodoro Focus")
            quiet_hud.timers_changed_signal.emit(tm_p.list_timers())
            app.processEvents()
            self.assertFalse(quiet_hud.isVisible())
            self.assertFalse(quiet_hud.timers_widget.isHidden())
            quiet_hud.set_sleep_mode(False, animate=False)
            quiet_hud._last_ui_activity_at = 0.0
            quiet_hud._focus_grace_until = 0.0
            self.assertTrue(quiet_hud.can_idle_sleep())
            self.assertTrue(quiet_hud.should_hide_on_focus_loss())
            tm_p.cancel_timer(t_bg["id"])
            quiet_hud.timers_widget._ticker.stop()
            quiet_hud.close()
            quiet_hud.deleteLater()

            pomo.dismiss_from_screen()
            pomo.close()
            pomo.deleteLater()

            coach.close()


    def test_eco_on_demand_mic_wake_and_control_button(self) -> None:
        from unittest.mock import patch

        from PySide6.QtWidgets import QApplication

        from navox.ui.control_center import NavoxControlWindow
        from navox.ui.hud_window import NavoxHudWindow

        eco_cfg = NavoxConfig(
            gemini_api_key="test-key",
            assistant_name="Navox",
            user_name="Shamshodbek",
            wake_word_enabled=False,
            data_dir=self.tmp_dir / "eco_data",
            indexed_dirs=[self.tmp_dir / "docs"],
        )
        audio = AudioEngine(capture_enabled=False)
        self.assertFalse(audio._capture_enabled)
        audio.set_capture_enabled(True)
        self.assertTrue(audio._capture_enabled)
        audio.set_capture_enabled(False)
        self.assertFalse(audio._capture_enabled)

        eco_cfg.data_dir.mkdir(parents=True, exist_ok=True)
        mem = MemoryEngine(eco_cfg.db_path)
        prof = SystemProfiler()
        tools = ToolRegistry(eco_cfg, prof, mem)
        states: list[str] = []
        agent = NavoxLiveAgent(
            config=eco_cfg,
            profiler=prof,
            memory=mem,
            tools=tools,
            audio=audio,
            on_state=states.append,
        )
        # Eco default: starts asleep with mic capture off even when wake_word_enabled=False
        self.assertFalse(agent.is_awake)
        self.assertFalse(agent._streaming_mic)
        self.assertFalse(audio._capture_enabled)

        # Sending text wakes Live session on-demand WITHOUT enabling mic capture
        agent.send_text("salom navox")
        self.assertTrue(agent.is_awake)
        self.assertFalse(agent._streaming_mic)
        self.assertFalse(audio._capture_enabled)
        self.assertIn("connecting", states)

        # Sleep resets capture cleanly back to wake_word_enabled (False in Eco mode)
        agent.sleep(play_chime=False, reason="test")
        self.assertFalse(agent.is_awake)
        self.assertFalse(audio._capture_enabled)

        # Clicking Mic explicitly wakes & enables hardware mic capture
        agent.wake("mic_button", stream_mic=True)
        self.assertTrue(agent.is_awake)
        self.assertTrue(agent._streaming_mic)
        self.assertTrue(audio._capture_enabled)
        mem.close()

        app = QApplication.instance() or QApplication([])
        _ = app
        hud = NavoxHudWindow(eco_cfg)
        self.assertTrue(hasattr(hud, "control_btn"))
        self.assertIsNotNone(hud.control_btn)
        hud.close()

        with (
            patch("navox.ui.control_center.save_env_value") as mock_save,
            patch("navox.ui.control_center.send_ipc_command") as mock_ipc,
        ):
            ctrl = NavoxControlWindow(eco_cfg)
            self.assertFalse(ctrl.power_wake_check.isChecked())
            self.assertFalse(ctrl.wake_check.isChecked())
            ctrl.power_wake_check.setChecked(True)
            self.assertTrue(ctrl.wake_check.isChecked())
            mock_save.assert_called_with("NAVOX_WAKE_WORD_ENABLED", "true")
            mock_ipc.assert_any_call({"action": "reload_voice"})
            ctrl.close()


if __name__ == "__main__":
    unittest.main()
