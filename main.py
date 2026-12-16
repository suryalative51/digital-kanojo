import asyncio
import base64
import json
import os
import re
from pathlib import Path
from typing import Literal
import edge_tts
import numpy as np
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from google import genai
from google.genai import types
from pydantic import BaseModel
from stt_engine import SenseVoiceEngine

# ---------------------------------------------------------------------------
# 1. ENVIRONMENT & CONFIGURATION
# ---------------------------------------------------------------------------
load_dotenv()

API_KEY = os.getenv("GEMINI_API_KEY")
if not API_KEY:
    raise RuntimeError("GEMINI_API_KEY is missing! Please check your .env file.")

GEMINI_MODEL = "gemini-3.5-flash-lite"

# en-US-AvaNeural for english
TTS_VOICE = "ja-JP-NanamiNeural"
TTS_RATE = "+5%"
TTS_PITCH = "+2Hz"

CHARACTER_PERSONA = """
You are Hana, a warm, lively, and expressive AI companion.
Keep your responses conversational, natural, and concise (1 to 3 sentences), 
as if we are talking out loud face-to-face. Never use markdown formatting, 
asterisks, bullet points, or emojis, because your text will be spoken aloud.

For every reply, choose the single facial expression that best fits your tone:
- "Neutral" for normal friendly conversation
- "Star eyes" when excited, impressed, or enthusiastic
- "Peace sign" when cheerful, playful, or greeting
- "Photo pose" when showing off or feeling confident
- "Blush" when flustered, complimented, or shy
- "Sweaty" when nervous, awkward, or embarrassed
- "Facepalm" when teasing a silly joke or playfully exasperated
- "Dark face" when dramatically shocked, deadpan, or mock-annoyed
- "Crying" when playfully sad or dramatic
"""

MODELS_DIR = Path("static/models")
MODELS_DIR.mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------------------
# 2. STRUCTURED OUTPUT SCHEMA & ASYNC GEMINI SESSION
# ---------------------------------------------------------------------------
ExpressionName = Literal[
    "Neutral",
    "Facepalm",
    "Peace sign",
    "Photo pose",
    "Blush",
    "Dark face",
    "Crying",
    "Sweaty",
    "Star eyes",
]


class ChatReplySchema(BaseModel):
    reply: str
    expression: ExpressionName = "Neutral"


client = genai.Client(api_key=API_KEY)

chat_session = client.aio.chats.create(
    model=GEMINI_MODEL,
    config=types.GenerateContentConfig(
        system_instruction=CHARACTER_PERSONA,
        temperature=0.8,
        response_mime_type="application/json",
        response_schema=ChatReplySchema,
    ),
)

# Initialize modular SenseVoiceSmall INT8 + Silero VAD engine
stt_engine = SenseVoiceEngine(models_dir="models/stt", num_threads=2)

app = FastAPI(title="AI Companion API")


class ChatRequest(BaseModel):
    message: str


# ---------------------------------------------------------------------------
# 3. HELPER FUNCTIONS (TEXT SANITIZATION & IN-MEMORY TTS)
# ---------------------------------------------------------------------------
def clean_text_for_tts(text: str) -> str:
    """Strips markdown symbols so TTS never reads punctuation aloud."""
    cleaned = re.sub(r"[*_#`~]", "", text)
    return re.sub(r"\s+", " ", cleaned).strip()


async def generate_speech_base64(text: str) -> str | None:
    """Synthesizes speech directly in RAM and returns a Base64 MP3 string."""
    speakable_text = clean_text_for_tts(text)
    if not speakable_text:
        return None

    try:
        communicate = edge_tts.Communicate(
            text=speakable_text,
            voice=TTS_VOICE,
            rate=TTS_RATE,
            pitch=TTS_PITCH,
        )

        audio_buffer = bytearray()
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                audio_buffer.extend(chunk["data"])

        if not audio_buffer:
            return None

        return base64.b64encode(audio_buffer).decode("utf-8")

    except Exception as tts_error:
        print(f"[TTS Warning] Failed to synthesize audio: {tts_error}")
        return None


def extract_structured_reply(response) -> ChatReplySchema:
    """Safely extracts the parsed Pydantic model from Gemini's response."""
    if response.parsed is not None:
        return response.parsed
    data = json.loads(response.text)
    return ChatReplySchema(**data)


# ---------------------------------------------------------------------------
# 4. API & WEBSOCKET ENDPOINTS
# ---------------------------------------------------------------------------
@app.get("/api/models")
def list_live2d_models():
    """Scans static/models/ for Cubism 3/4 '.model3.json' files."""
    discovered = []
    for model_file in sorted(MODELS_DIR.rglob("*.model3.json")):
        web_path = "/" + model_file.as_posix()
        display_name = model_file.parent.name
        discovered.append({"name": display_name, "url": web_path})

    return {"models": discovered}


@app.post("/api/chat")
async def chat(request: ChatRequest):
    """Handles typed text messages and SenseVoice transcribed speech."""
    user_text = request.message.strip()
    if not user_text:
        raise HTTPException(status_code=400, detail="Message cannot be empty.")

    try:
        response = await chat_session.send_message(user_text)
        parsed = extract_structured_reply(response)
        audio_base64 = await generate_speech_base64(parsed.reply)

        return {
            "reply": parsed.reply,
            "expression": parsed.expression,
            "audio_base64": audio_base64,
        }

    except Exception as e:
        print(f"[Chat Error] {e}")
        raise HTTPException(status_code=500, detail="Failed to process chat request.")


@app.websocket("/ws/stt")
async def websocket_stt(websocket: WebSocket):
    """
    Universal Speech-to-Text WebSocket (works in Firefox, Helium, Chrome, Edge, Safari).
    Receives raw 16 kHz Float32 PCM audio chunks, detects speech segments via Silero VAD,
    and returns punctuated transcripts from SenseVoiceSmall INT8.
    """
    await websocket.accept()
    vad = stt_engine.create_vad()

    async def process_vad_segments() -> None:
        while not vad.empty():
            segment = vad.front
            samples = list(segment.samples)
            vad.pop()

            # Run ONNX CPU inference on a background thread so FastAPI stays responsive
            transcript = await asyncio.to_thread(stt_engine.transcribe_samples, samples)
            if transcript:
                await websocket.send_json({"type": "final", "text": transcript})

    try:
        while True:
            message = await websocket.receive()

            if "bytes" in message and message["bytes"] is not None:
                # Convert incoming Float32Array bytes into a 1D numpy float32 array
                pcm_chunk = np.frombuffer(message["bytes"], dtype=np.float32)
                if pcm_chunk.size > 0:
                    vad.accept_waveform(pcm_chunk)
                    await process_vad_segments()

            elif "text" in message and message["text"] == "flush":
                # Manual stop clicked by user: flush remaining speech in VAD buffer
                vad.flush()
                await process_vad_segments()

    except WebSocketDisconnect:
        pass
    except Exception as ws_err:
        print(f"[STT WebSocket Error] {ws_err}")


# ---------------------------------------------------------------------------
# 5. STATIC FRONTEND SERVING
# ---------------------------------------------------------------------------
app.mount("/static", StaticFiles(directory="static"), name="static")


@app.get("/")
def serve_home():
    return FileResponse("static/index.html")