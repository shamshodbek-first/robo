# Navox AI Pro

**C++20-Accelerated Bilingual Desktop AI Copilot, Focus Coach, Floating Pomodoro & IELTS Active-Recall Studio for Linux (KDE Plasma 6 / Wayland)**

![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?style=flat-square&logo=python&logoColor=white)
![C++20](https://img.shields.io/badge/Native-C%2B%2B20-00599C?style=flat-square&logo=cplusplus&logoColor=white)
![Qt6](https://img.shields.io/badge/UI-PySide6%20%2F%20LayerShellQt-41CD52?style=flat-square&logo=qt&logoColor=white)
![Wayland](https://img.shields.io/badge/Desktop-KDE%20Plasma%206%20Wayland-1D99F3?style=flat-square&logo=kde&logoColor=white)

**Navox AI Pro** combines a low-latency **Gemini Live** voice & vision copilot, a **Raycast-style Spotlight launcher**, an **API-free Google Translate selection sparkle**, an independent **Pomodoro floating timer**, and a scientifically structured **IELTS Active-Recall + Focus Calendar Studio** — backed by 9 custom **C++20 native modules** compiled into `navox_native`.

---

## Visual Showcase

<table>
  <tr>
    <td width="50%" align="center">
      <b>Focus Calendar &amp; Habit Heatmap</b><br/>
      <img src="docs/screenshots/control_focus_calendar.png" alt="Focus Calendar and Habit Heatmap" width="100%"/>
    </td>
    <td width="50%" align="center">
      <b>IELTS Vocab Studio &amp; Batch Sprints</b><br/>
      <img src="docs/screenshots/control_vocab_studio.png" alt="IELTS Vocab Studio" width="100%"/>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <b>Aurora Active-Recall Learning Gate</b><br/>
      <img src="docs/screenshots/active_recall_gate.png" alt="Aurora Active Recall Gate" width="100%"/>
    </td>
    <td width="50%" align="center">
      <b>Floating Top-Right Pomodoro Studio</b><br/>
      <img src="docs/screenshots/pomodoro_widget.png" alt="Floating Pomodoro Widget" width="100%"/>
    </td>
  </tr>
</table>

---

## Key Capabilities

### 1. Native C++20 Core (`native/src/`)
Engineered for near-zero latency on Linux Wayland without Python polling overhead:
- **`layer_shell.cpp` & `visual_native.cpp`** — Wayland `LayerShellQt` floating surfaces with KWin blur and hardware-friendly `QPixmap`/pixel rendering.
- **`audio_dsp.cpp` & `wake_engine.cpp`** — WebRTC APM (`AEC3`), RNNoise suppression, PipeWire capture, and offline wake-word detection (`Sherpa-ONNX` / `Vosk` / `Silero VAD`).
- **`screen_vision.cpp` & `desktop_events.cpp`** — KWin `ScreenShot2` screen capture, `Tesseract` OCR, and `AT-SPI2` caret tracking.
- **`input_native.cpp`, `spotlight_index.cpp` & `sys_native.cpp`** — `evdev` + `uinput` Wayland pointer/keyboard automation, fast app/file Spotlight indexing, and SQLite/system helpers.

### 2. Zero-API-Key Google Translate Sparkle & Writing Studio (`navox/ui/selection_popup.py`, `navox/core/apple_suite.py`)
- Highlight text in any app to summon the compact floating **`✨` Sparkle Pill**.
- **Instant API-Free Translation:** Powered directly by Google Translate (`translate.googleapis.com`) with a persistent keep-alive HTTP session and 256-entry LRU cache — works even with `GEMINI_API_KEY` unset.
- **Smart Bidirectional `Auto`:** Automatically flips English → Uzbek (or your preferred secondary language) and non-English → English, alongside 1-click targets (`O'zbek`, `English`, `Русский`, `Türk`).
- **Gemini Writing Tools:** Optional fast zero-thinking-budget `Proofread`, `Rewrite`, `Summarize`, and `Compose` inline modes.

### 3. Standalone Floating Pomodoro Widget (`navox/ui/pomodoro_overlay.py`)
- Docks cleanly below the desktop top panel (`LayerShellQt`, `KB_NONE` — never steals keyboard focus while coding or reading).
- Collapses between a minimal corner pill and a full **Pomodoro Studio** card with a 25 FPS radial `CircularTimerRing`, 4-cycle Tomato tracker, `+5m`, and one-click `25m / 50m / 15m / 5m` presets.
- Automatically tracks completed Focus sessions into `FocusCoachEngine`.

### 4. IELTS Active Recall & Deep-Work Batching (`navox/ui/focus_studio.py`, `navox/core/focus_coach.py`)
- **Batch-First Design:** Distracting random interval pop-ups are disabled by default and automatically suppressed while reading, solving algorithms, or working in browsers, IDEs, and terminals.
- **Timed Batch Sprints (`5m / 10m / 15m / 20m`):** Dedicated countdown study blocks directly inside `Vocab Studio` or scheduled as daily blocks in `Focus Calendar`.
- **Line-by-Line Word Importer:** Paste raw English words without translations; AI enriches definitions, Uzbek meanings, collocations, examples, and memory hooks.
- **General American (US) Pronunciation:** Automatic IPA + readable phonetic transcription via `espeak-ng -v en-us` with 1-click **Listen**.
- **Collocation-First Recall & `★ Hard` Queue:** Accepts the target word, common collocation chunk, or a full original user sentence checked by AI.

### 5. Eco Voice Copilot, Voiceprint Security & Local API
- **Eco Mode (`Alt+Space` / Wake Word):** Connects microphone and Gemini Live streaming only on demand, sleeping automatically after idle timeout.
- **Voiceprint Verification (`navox/core/voice_trainer.py`):** Learns your voice so background audio or other speakers won't wake the assistant.
- **Responsive Obsidian Prism Control Center (`navox/ui/control_center.py`):** Adapts cleanly from full-screen to compact half-screen layouts (`1x4` / `2x2` KPI grid, `1`/`2`-column auto-reflow, internal page scrolling).
- **Local Foundation API (`navox/core/foundation_api.py`):** Exposes a local HTTP endpoint (`127.0.0.1:8765`) for scripts and third-party apps.

---

## Architecture Overview

```text
navox-ai/
├── native/
│   ├── CMakeLists.txt           # C++20 shared library build (Qt6, LayerShellQt, WebRTC, RNNoise, Tesseract)
│   ├── build.sh
│   ├── include/navox_native.h
│   └── src/                     # 9 C++20 native modules -> navox_native.so
├── navox/
│   ├── main.py                  # Daemon lifecycle, Wayland IPC, hotkeys & overlay orchestration
│   ├── config.py                # Typed environment configuration (.env)
│   ├── core/                    # Live client, audio DSP, Spotlight, Focus Coach, Apple Suite, Timers, API
│   ├── tools/                   # Shell, web search, files, vision & evdev input tools + safety guard
│   └── ui/                      # HUD Spotlight, Control Center, Focus Studio, Pomodoro, Selection Popup
├── scripts/                     # KDE shortcut & environment setup helpers
├── tests/                       # Automated PySide6 & core unit test suite
└── run.sh
```

---

## Quick Start

### 1. System & Python Setup
```bash
git clone git@github.com:shamshodbek-first/navox-ai.git
cd navox-ai

python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

### 2. Build the C++20 Native Core *(recommended on KDE Plasma 6 / Wayland)*
```bash
./native/build.sh
```

### 3. Configure Environment
```bash
cp .env.example .env
# Edit .env to add GEMINI_API_KEY (optional for Google Translate Sparkle, Pomodoro & Focus Calendar)
```

### 4. Run
```bash
# Start full desktop daemon (Spotlight HUD, Sparkle Translate, Pomodoro, Hotkeys)
./run.sh

# Open Control Center directly (Focus Calendar & IELTS Vocab Studio)
./run.sh --control --focus

# Headless terminal CLI mode
./run.sh --cli
```

---

## Running Tests
```bash
QT_QPA_PLATFORM=offscreen PYTHONPATH=. .venv/bin/python -m unittest discover -s tests -v
```
