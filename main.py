import base64
import json
import os
import re
from pathlib import Path
from typing import Literal
import edge_tts
from dotenv import load_dotenv
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from google import genai
from google.genai import types
from pydantic import BaseModel

# ---------------------------------------------------------------------------
# 1. ENVIRONMENT & CONFIGURATION
# ---------------------------------------------------------------------------
load_dotenv()

API_KEY = os.getenv("GEMINI_API_KEY")
if not API_KEY:
    raise RuntimeError("GEMINI_API_KEY is missing! Please check your .env file.")

TTS_VOICE = "en-US-AvaNeural"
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


class VoiceChatResponse(BaseModel):
    transcript: str
    reply: str
    expression: ExpressionName = "Neutral"


client = genai.Client(api_key=API_KEY)

chat_session = client.aio.chats.create(
    model="gemini-3.5-flash-lite",
    config=types.GenerateContentConfig(
        system_instruction=CHARACTER_PERSONA,
        temperature=0.8,
        response_mime_type="application/json",
        response_schema=VoiceChatResponse,
    ),
)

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


def extract_structured_reply(response) -> VoiceChatResponse:
    """Safely extracts the parsed Pydantic model from Gemini's response."""
    if response.parsed is not None:
        return response.parsed
    data = json.loads(response.text)
    return VoiceChatResponse(**data)


# ---------------------------------------------------------------------------
# 4. API ENDPOINTS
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
    """Handles typed text messages and Web Speech transcripts."""
    user_text = request.message.strip()
    if not user_text:
        raise HTTPException(status_code=400, detail="Message cannot be empty.")

    try:
        response = await chat_session.send_message(user_text)
        parsed = extract_structured_reply(response)
        audio_base64 = await generate_speech_base64(parsed.reply)

        return {
            "transcript": user_text,
            "reply": parsed.reply,
            "expression": parsed.expression,
            "audio_base64": audio_base64,
        }

    except Exception as e:
        print(f"[Text Chat Error] {e}")
        raise HTTPException(status_code=500, detail="Failed to process chat request.")


@app.post("/api/voice-chat")
async def voice_chat(audio: UploadFile = File(...)):
    """Handles raw microphone audio blobs from Firefox/Safari/Mobile."""
    try:
        audio_bytes = await audio.read()
        if not audio_bytes or len(audio_bytes) < 500:
            raise HTTPException(status_code=400, detail="Recorded audio was empty or too short.")

        raw_mime = audio.content_type or "audio/ogg"
        clean_mime = raw_mime.split(";")[0].strip()

        audio_part = types.Part.from_bytes(
            data=audio_bytes,
            mime_type=clean_mime,
        )
        instruction = (
            "Listen to the user's voice recording. Put the exact transcription of what "
            "they said into 'transcript', your spoken answer into 'reply', and the matching "
            "facial expression into 'expression'."
        )

        response = await chat_session.send_message([audio_part, instruction])
        parsed = extract_structured_reply(response)
        audio_base64 = await generate_speech_base64(parsed.reply)

        return {
            "transcript": parsed.transcript,
            "reply": parsed.reply,
            "expression": parsed.expression,
            "audio_base64": audio_base64,
        }

    except HTTPException:
        raise
    except Exception as e:
        print(f"[Voice Chat Error] {e}")
        raise HTTPException(status_code=500, detail="Failed to process voice audio.")


# ---------------------------------------------------------------------------
# 5. STATIC FRONTEND SERVING
# ---------------------------------------------------------------------------
app.mount("/static", StaticFiles(directory="static"), name="static")


@app.get("/")
def serve_home():
    return FileResponse("static/index.html")