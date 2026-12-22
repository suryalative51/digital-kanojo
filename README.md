# Project Digital Kanojo

![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-Backend-009688?logo=fastapi&logoColor=white)
![Live2D](https://img.shields.io/badge/Live2D-Cubism%204-ff69b4)
![uv](https://img.shields.io/badge/Package%20Manager-uv-DE5FE9)
![License](https://img.shields.io/badge/Platform-Windows%2011%20%7C%20Mobile%20Web-0ea5e9)

A lightweight, self-hosted **digital AI companion** web app powered by an interactive **Live2D** character, local speech-to-text, tuned neural TTS, and a glassy **Frutiger Aero** UI—built to run smoothly on modest hardware and accessible on both desktop and mobile over local Wi-Fi.

---

## ✨ Features

- **Interactive Live2D Stage** — Cubism 4 rendering in the browser with real-time Web Audio lip sync, LLM-driven facial expressions (auto-reset after speech), head/body touch reactions, drag/scale/height controls, and custom wallpapers.
- **Local Speech-to-Text (STT)** — Browser 16 kHz PCM capture streamed over WebSocket (`/ws/stt`) to `sherpa-onnx` (`SenseVoiceSmall` INT8 + Silero VAD) with live volume metering and pause-to-send.
- **Tuned Voice Output (TTS + DSP)** — Edge-TTS with live-switchable **Japanese** (`ja-JP-NanamiNeural`) and **English** (`en-US-AvaNeural`) presets, processed in RAM through FFmpeg + SciPy (48 kHz EQ, soft-knee compression, RMS leveling, soft limiter → 24 kHz mono PCM16 WAV, with clean MP3 fallback).
- **Modular LLM Backends** — Swap between **Google Gemini** (`gemini-3.5-flash-lite`) and any **OpenAI-compatible** endpoint (configured for **Cloudflare Workers AI** out of the box, with JSON Mode auto-fallback, empty/thinking-only reply filtering, and ready-to-uncomment Groq/OpenRouter templates).
- **Distraction-Free Call Mode** — Full-screen Live2D voice call overlay with live status indicator, call timer, toggleable subtitles, real-time `<canvas>` audio visualizer, and Screen Wake Lock support.
- **Core Memory Notebook** — Persistent facts saved in human-readable `memory.json` with pin/delete UI in the sidebar, atomic writes (`fsync` + `os.replace`) with rollback safety, and caps of 30 saved / 20 prompted notes (160 chars max).
- **Time-of-Day Awareness & Glow** — Injects your local time into character mood prompts and shifts an ambient Frutiger Aero wash across Morning, Afternoon, Evening, Night, and Late Night (toggleable).
- **Frutiger Aero UI & Dark Mode** — Light and dark blue glossy themes, collapsible sidebar, desktop split-screen layout, and mobile portrait full-screen stage with a slide-up chat sheet and floating voice dock.
- **Chat Export & Import** — Save or restore conversations as readable `.txt` files while preserving expression tags and guarding against stale mid-flight replies.

---

## 🛠️ Tech Stack

| Layer              | Technology                                                                          |
| :----------------- | :---------------------------------------------------------------------------------- |
| **Backend**        | Python 3.12, FastAPI, Uvicorn, HTTPX, Pydantic                                      |
| **LLMs**           | `google-genai` (Gemini) / OpenAI-compatible HTTP API (Cloudflare Workers AI)        |
| **STT (Local)**    | `sherpa-onnx` (`SenseVoiceSmall` INT8 + Silero VAD) via WebSocket                   |
| **TTS & Audio FX** | `edge-tts`, FFmpeg, NumPy, SciPy                                                    |
| **Memory**         | Atomic JSON notebook (`memory_store.py` → `memory.json`)                            |
| **Frontend**       | Vanilla HTML/CSS/JS, PixiJS 6.5.10, Live2D Cubism Core, `pixi-live2d-display` 0.4.0 |

---

## 📁 Project Structure

```text
Project Digital Kanojo/
├── main.py                  # FastAPI server, LLM adapters, TTS/STT & API routes
├── character_config.py      # Quick switches: provider, Live2D model, persona & TTS presets
├── memory_store.py          # Atomic Core Memory Notebook (memory.json)
├── stt_engine.py            # Local SenseVoiceSmall + Silero VAD wrapper
├── voice_fx.py              # Lightweight 48 kHz EQ & dynamics processor + audition tool
├── start.bat                # Windows quick-start script
├── .env                     # API keys (do not commit)
├── certs/                   # Optional mkcert SSL certs for mobile HTTPS mic access
│   ├── cert.pem
│   └── key.pem
├── models/
│   └── stt/                 # Local SenseVoiceSmall INT8 + Silero VAD model files
└── static/
    ├── index.html
    ├── style.css
    ├── app.js
    ├── features.js          # Time Glow, Core Memory UI & Call Mode visualizer
    ├── live2d-controller.js
    └── models/
        └── march7/          # Drop Cubism 4 model folders here (*.model3.json)
```

---

## 🚀 Setup from Scratch

### 1. Prerequisites

- **Python 3.12** and **[uv](https://docs.astral.sh/uv/)**
- **FFmpeg** on your system `PATH` _(optional — required for `voice_fx.py` DSP; falls back to raw MP3 if missing)_
- **mkcert** _(optional — needed for HTTPS microphone access on phones over local Wi-Fi)_

### 2. Install Python Dependencies

From the project root:

```powershell
uv init
uv add fastapi "uvicorn[standard]" httpx google-genai edge-tts python-dotenv pydantic numpy scipy sherpa-onnx
```

### 3. Add Models

- **Live2D Model:** Place your Cubism 4 model folder (containing `*.model3.json`) inside `static/models/<folder_name>/` (default: `static/models/march7/`).
- **Local STT Model:** Place your `SenseVoiceSmall` INT8 and Silero VAD files inside `models/stt/`.

### 4. Configure Environment Variables

Create a `.env` file in the project root with the keys for the provider you use:

```env
# Required when ACTIVE_PROVIDER = "gemini"
GEMINI_API_KEY=your_gemini_api_key

# Required when ACTIVE_PROVIDER = "cloudflare"
CLOUDFLARE_ACCOUNT_ID=your_cloudflare_account_id
CLOUDFLARE_API_TOKEN=your_cloudflare_api_token
```

### 5. Optional: Local HTTPS Certificates for Mobile Mic Access

Browsers require `localhost` or HTTPS to allow microphone capture (`getUserMedia`). To use voice input from your phone on the same Wi-Fi network:

```powershell
mkdir certs
mkcert -install
mkcert -cert-file certs/cert.pem -key-file certs/key.pem localhost 127.0.0.1 YOUR_LAN_IP
```

Install the `mkcert` root CA on your phone if needed so it trusts your local server.

---

## ▶️ Running the App

**Quick Start (Windows):**

```powershell
start.bat
```

**Localhost (Desktop):**

```powershell
uv run uvicorn main:app --reload
```

Open `http://127.0.0.1:8000` in your browser.

**Local Network HTTPS (Desktop + Mobile Mic):**

```powershell
uv run uvicorn main:app --host 0.0.0.0 --port 8000 --ssl-keyfile certs/key.pem --ssl-certfile certs/cert.pem --reload
```

Open `https://YOUR_LAN_IP:8000` on your phone.

**Audition Voice Presets (Optional):**

```powershell
uv run python voice_fx.py
```

Outputs raw and processed test clips (`fx_test_ja.*` / `fx_test_en.*`) using your current `TTS_PRESETS`.

---

## ⚙️ Quick Configuration

Edit the top of `character_config.py` (Uvicorn reloads automatically on save):

```python
ACTIVE_PROVIDER = "cloudflare"   # "gemini" or "cloudflare"
ACTIVE_MODEL = "march7"          # Key inside MODELS (e.g., "march7", "mao_pro")
ACTIVE_TTS_LANGUAGE = "ja"       # Default voice: "ja" or "en"
```

- **Switch languages live:** Use the **Voice** toggle inside the sidebar menu without restarting.
- **Keep secrets out of Git:** Add `.env`, `certs/`, `memory.json`, `models/stt/`, `fx_test_*`, `.venv/`, and any third-party Live2D model files to `.gitignore` before pushing.
- **No Node build step:** Live2D and PixiJS load directly from CDN, so everything runs with just Python and a browser.
