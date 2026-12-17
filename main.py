import asyncio
import base64
import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Literal
import edge_tts
import numpy as np
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from google import genai
from google.genai import types
from pydantic import BaseModel, create_model
from character_config import get_active_model_config
from stt_engine import SenseVoiceEngine

# ---------------------------------------------------------------------------
# 1. ENVIRONMENT & ACTIVE MODEL CONFIGURATION
# ---------------------------------------------------------------------------
load_dotenv()

API_KEY = os.getenv("GEMINI_API_KEY")
if not API_KEY:
    raise RuntimeError("GEMINI_API_KEY is missing! Please check your .env file.")

GEMINI_MODEL = "gemini-3.5-flash-lite"

ACTIVE_MODEL_KEY, MODEL_CFG = get_active_model_config()
CHARACTER_NAME: str = MODEL_CFG.get("character_name", MODEL_CFG["display_name"])
TTS_VOICE: str = MODEL_CFG.get("tts_voice", "en-US-AvaNeural")
TTS_RATE: str = MODEL_CFG.get("tts_rate", "+5%")
TTS_PITCH: str = MODEL_CFG.get("tts_pitch", "+2Hz")

MODELS_DIR = Path("static/models")
MODELS_DIR.mkdir(parents=True, exist_ok=True)

# Build expression list & system instruction dynamically from character_config.py
EXPRESSION_MAP: dict[str, str] = MODEL_CFG.get("expressions") or {"Neutral": "normal conversation"}
ALLOWED_EXPRESSIONS: list[str] = list(EXPRESSION_MAP.keys())
if "Neutral" not in ALLOWED_EXPRESSIONS:
    ALLOWED_EXPRESSIONS.insert(0, "Neutral")

expression_rules_text = "\n".join(
    f'- "{name}" when {desc}' for name, desc in EXPRESSION_MAP.items()
)

CHARACTER_PERSONA = (
    f"{MODEL_CFG['persona'].strip()}\n\n"
    "For every reply, choose the single facial expression that best fits your tone:\n"
    f"{expression_rules_text}"
)


# ---------------------------------------------------------------------------
# 2. DYNAMIC STRUCTURED OUTPUT SCHEMA & GEMINI SESSION MANAGEMENT
# ---------------------------------------------------------------------------
def build_expression_literal(names: list[str]):
    """Safely creates a typing.Literal from a dynamic list of expression names."""
    if len(names) == 1:
        return Literal[names[0]]
    return Literal.__getitem__(tuple(names))


ExpressionLiteral = build_expression_literal(ALLOWED_EXPRESSIONS)

ChatReplySchema = create_model(
    "ChatReplySchema",
    reply=(str, ...),
    expression=(ExpressionLiteral, "Neutral"),
)

client = genai.Client(api_key=API_KEY)


def build_chat_session(history: list[types.Content] | None = None):
    """Creates a fresh async Gemini chat session, optionally seeded with past history."""
    return client.aio.chats.create(
        model=GEMINI_MODEL,
        config=types.GenerateContentConfig(
            system_instruction=CHARACTER_PERSONA,
            temperature=0.8,
            response_mime_type="application/json",
            response_schema=ChatReplySchema,
        ),
        history=history,
    )


# Track chat history explicitly so Export, Import, and Reset stay 100% accurate
chat_session = build_chat_session()
conversation_history: list[dict] = []  # Each item: {"role": "user"|"model", "text": str, "expression": str|None}
session_version: int = 0               # Incremented on Reset/Import to ignore stale in-flight replies
session_lock = asyncio.Lock()

# Initialize modular SenseVoiceSmall INT8 + Silero VAD engine
stt_engine = SenseVoiceEngine(models_dir="models/stt", num_threads=2)

app = FastAPI(title="AI Companion API")


class ChatRequest(BaseModel):
    message: str


class ImportChatRequest(BaseModel):
    content: str


# ---------------------------------------------------------------------------
# 3. HELPER FUNCTIONS (MODEL RESOLVER, TTS, EXPORT/IMPORT PARSERS)
# ---------------------------------------------------------------------------
def resolve_active_model_url() -> tuple[str | None, str | None]:
    """
    Finds the first '*.model3.json' inside static/models/<folder_name>/.
    Returns (web_url, error_message).
    """
    folder_name = MODEL_CFG["folder_name"]
    base_resolved = MODELS_DIR.resolve()
    target_dir = (MODELS_DIR / folder_name).resolve()

    # Guard against accidental path traversal
    if base_resolved not in target_dir.parents and target_dir != base_resolved:
        return None, f"Invalid folder_name '{folder_name}' in character_config.py."

    if not target_dir.exists():
        found_folders = [p.name for p in sorted(MODELS_DIR.iterdir()) if p.is_dir()]
        hint = f" Found folders: {', '.join(found_folders)}." if found_folders else ""
        return None, f"Folder 'static/models/{folder_name}/' was not found.{hint}"

    model_files = sorted(target_dir.rglob("*.model3.json"))
    if not model_files:
        return None, f"No '.model3.json' file found inside 'static/models/{folder_name}/'."

    # Convert Windows path separators cleanly to a web URL
    relative_path = model_files[0].resolve().relative_to(Path(".").resolve())
    return "/" + relative_path.as_posix(), None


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


def extract_structured_reply(response) -> tuple[str, str]:
    """Safely extracts (reply_text, expression_name) from Gemini's response."""
    if response.parsed is not None:
        reply_text = response.parsed.reply
        expr_name = str(response.parsed.expression)
    else:
        data = json.loads(response.text)
        reply_text = str(data.get("reply", ""))
        expr_name = str(data.get("expression", "Neutral"))

    if expr_name not in ALLOWED_EXPRESSIONS:
        expr_name = "Neutral"
    return reply_text, expr_name


def format_history_as_txt(history: list[dict]) -> str:
    """Exports conversation history into a clean, human-readable .txt format."""
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    lines = [
        "=== AI COMPANION CHAT EXPORT v1 ===",
        f"Character: {CHARACTER_NAME}",
        f"Model: {ACTIVE_MODEL_KEY}",
        f"Exported: {timestamp}",
        "# Keep the '>>>' marker lines intact if you want to import this chat later.",
        "",
    ]

    for item in history:
        if item["role"] == "user":
            lines.append(">>> USER")
            lines.append(item["text"])
        else:
            expr = item.get("expression") or "Neutral"
            lines.append(f">>> ASSISTANT [expression: {expr}]")
            lines.append(item["text"])
        lines.append("")

    return "\n".join(lines).strip() + "\n"


MARKER_REGEX = re.compile(r"^>>> (USER|ASSISTANT)(?:\s+\[expression:\s*(.*?)\])?\s*$")


def parse_history_from_txt(raw_text: str) -> list[dict]:
    """Parses an exported .txt chat log back into structured message items."""
    parsed: list[dict] = []
    current_role: str | None = None
    current_expr: str | None = None
    buffer: list[str] = []

    def flush_entry() -> None:
        if current_role is None:
            return
        text = "\n".join(buffer).strip()
        if not text:
            return
        expr = current_expr
        if current_role == "model":
            expr = expr if (expr in ALLOWED_EXPRESSIONS) else "Neutral"
        parsed.append({"role": current_role, "text": text, "expression": expr})

    for line in raw_text.splitlines():
        match = MARKER_REGEX.match(line.strip())
        if match:
            flush_entry()
            role_label, expr_label = match.group(1), match.group(2)
            current_role = "user" if role_label == "USER" else "model"
            current_expr = expr_label.strip() if expr_label else "Neutral"
            buffer = []
        elif current_role is not None:
            buffer.append(line)

    flush_entry()
    return parsed


def build_gemini_history_contents(messages: list[dict]) -> list[types.Content]:
    """
    Converts parsed chat messages into alternating Gemini Content objects.
    Serializes model turns as JSON matching ChatReplySchema so Gemini stays consistent.
    """
    contents: list[types.Content] = []
    for item in messages:
        role = item["role"]
        # Gemini conversations should start with a user turn
        if not contents and role != "user":
            continue

        if role == "user":
            part_text = item["text"]
        else:
            part_text = json.dumps(
                {"reply": item["text"], "expression": item.get("expression") or "Neutral"},
                ensure_ascii=False,
            )

        # Merge consecutive same-role entries so Gemini never rejects history ordering
        if contents and contents[-1].role == role:
            if role == "user":
                prev_text = contents[-1].parts[0].text
                contents[-1] = types.Content(
                    role="user",
                    parts=[types.Part.from_text(text=f"{prev_text}\n{part_text}")],
                )
            else:
                prev_json = json.loads(contents[-1].parts[0].text)
                prev_json["reply"] = f"{prev_json['reply']} {item['text']}".strip()
                prev_json["expression"] = item.get("expression") or "Neutral"
                contents[-1] = types.Content(
                    role="model",
                    parts=[types.Part.from_text(text=json.dumps(prev_json, ensure_ascii=False))],
                )
        else:
            contents.append(
                types.Content(
                    role=role,
                    parts=[types.Part.from_text(text=part_text)],
                )
            )

    return contents


# ---------------------------------------------------------------------------
# 4. API & WEBSOCKET ENDPOINTS
# ---------------------------------------------------------------------------
@app.get("/api/active-model")
def get_active_model_info():
    """Returns metadata for the model currently selected in character_config.py."""
    model_url, error_msg = resolve_active_model_url()
    return {
        "model_key": ACTIVE_MODEL_KEY,
        "display_name": MODEL_CFG["display_name"],
        "character_name": CHARACTER_NAME,
        "folder_name": MODEL_CFG["folder_name"],
        "model_url": model_url,
        "default_scale": MODEL_CFG.get("default_scale", 1.0),
        "default_offset_y": MODEL_CFG.get("default_offset_y", 0),
        "expressions": ALLOWED_EXPRESSIONS,
        "touch_reactions": MODEL_CFG.get("touch_reactions", {"head": [], "body": []}),
        "error": error_msg,
    }


@app.post("/api/chat")
async def chat(request: ChatRequest):
    """Handles typed text messages and SenseVoice transcribed speech."""
    user_text = request.message.strip()
    if not user_text:
        raise HTTPException(status_code=400, detail="Message cannot be empty.")

    # Snapshot current session so a Reset mid-reply won't corrupt the new chat
    active_session = chat_session
    start_version = session_version

    try:
        response = await active_session.send_message(user_text)
        reply_text, expr_name = extract_structured_reply(response)

        # Save turn only if user didn't reset/import while waiting for Gemini
        async with session_lock:
            if session_version == start_version:
                conversation_history.append({"role": "user", "text": user_text, "expression": None})
                conversation_history.append({"role": "model", "text": reply_text, "expression": expr_name})
            else:
                return {"stale": True}

        audio_base64 = await generate_speech_base64(reply_text)
        return {
            "reply": reply_text,
            "expression": expr_name,
            "audio_base64": audio_base64,
        }

    except Exception as e:
        print(f"[Chat Error] {e}")
        raise HTTPException(status_code=500, detail="Failed to process chat request.")


@app.post("/api/chat/reset")
async def reset_chat():
    """Clears current chat memory and starts a fresh Gemini session."""
    global chat_session, conversation_history, session_version
    async with session_lock:
        session_version += 1
        conversation_history = []
        chat_session = build_chat_session()
    return {"status": "ok"}


@app.get("/api/chat/export")
async def export_chat():
    """Exports the current conversation session as a downloadable .txt file."""
    async with session_lock:
        snapshot = list(conversation_history)

    txt_content = format_history_as_txt(snapshot)
    file_stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"{ACTIVE_MODEL_KEY}_chat_{file_stamp}.txt"

    return Response(
        content=txt_content,
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.post("/api/chat/import")
async def import_chat(request: ImportChatRequest):
    """Restores a previously exported .txt chat file into Gemini memory and UI."""
    global chat_session, conversation_history, session_version

    parsed_messages = parse_history_from_txt(request.content)
    if not parsed_messages:
        raise HTTPException(
            status_code=400,
            detail="No valid messages found. Please select a .txt file exported from this app.",
        )

    gemini_history = build_gemini_history_contents(parsed_messages)

    async with session_lock:
        session_version += 1
        conversation_history = parsed_messages
        chat_session = build_chat_session(history=gemini_history if gemini_history else None)

    return {
        "status": "ok",
        "count": len(parsed_messages),
        "messages": parsed_messages,
    }


@app.websocket("/ws/stt")
async def websocket_stt(websocket: WebSocket):
    """Universal Speech-to-Text WebSocket (SenseVoiceSmall INT8 + Silero VAD)."""
    await websocket.accept()
    vad = stt_engine.create_vad()

    async def process_vad_segments() -> None:
        while not vad.empty():
            segment = vad.front
            samples = list(segment.samples)
            vad.pop()

            transcript = await asyncio.to_thread(stt_engine.transcribe_samples, samples)
            if transcript:
                await websocket.send_json({"type": "final", "text": transcript})

    try:
        while True:
            message = await websocket.receive()

            if "bytes" in message and message["bytes"] is not None:
                pcm_chunk = np.frombuffer(message["bytes"], dtype=np.float32)
                if pcm_chunk.size > 0:
                    vad.accept_waveform(pcm_chunk)
                    await process_vad_segments()

            elif "text" in message and message["text"] == "flush":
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