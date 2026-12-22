import asyncio
import base64
import json
import re
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Literal
import edge_tts
import httpx
import numpy as np
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from google import genai
from google.genai import types
from pydantic import BaseModel, create_model

from character_config import (
    ACTIVE_TTS_LANGUAGE,
    TTS_PRESETS,
    get_active_model_config,
    get_active_provider_config,
)
from stt_engine import SenseVoiceEngine
from voice_fx import VoiceFXProcessor
from memory_store import MAX_MEMORIES, MAX_MEMORY_LENGTH, MAX_PROMPT_MEMORIES, MemoryStore

# ---------------------------------------------------------------------------
# 1. ENVIRONMENT & CONFIG LOADING
# ---------------------------------------------------------------------------
load_dotenv()

ACTIVE_MODEL_KEY, MODEL_CFG = get_active_model_config()
ACTIVE_PROVIDER_KEY, PROVIDER_CFG = get_active_provider_config()

CHARACTER_NAME: str = MODEL_CFG.get("character_name", MODEL_CFG["display_name"])
TTS_VOICE: str = MODEL_CFG.get("tts_voice", "en-US-AvaNeural")
TTS_RATE: str = MODEL_CFG.get("tts_rate", "+5%")
TTS_PITCH: str = MODEL_CFG.get("tts_pitch", "+2Hz")

MODELS_DIR = Path("static/models")
MODELS_DIR.mkdir(parents=True, exist_ok=True)

EXPRESSION_MAP: dict[str, str] = MODEL_CFG.get("expressions") or {"Neutral": "normal conversation"}
ALLOWED_EXPRESSIONS: list[str] = list(EXPRESSION_MAP.keys())
if "Neutral" not in ALLOWED_EXPRESSIONS:
    ALLOWED_EXPRESSIONS.insert(0, "Neutral")

expression_rules_text = "\n".join(
    f'- "{name}" when {desc}' for name, desc in EXPRESSION_MAP.items()
)

if ACTIVE_TTS_LANGUAGE not in TTS_PRESETS:
    raise ValueError(f"ACTIVE_TTS_LANGUAGE '{ACTIVE_TTS_LANGUAGE}' not found in TTS_PRESETS.")

active_tts_lang: str = ACTIVE_TTS_LANGUAGE


TIME_PERIODS = {
    "morning": {
        "label": "Morning",
        "mood_hint": "bright, fresh, and gently encouraging as the day starts",
    },
    "day": {
        "label": "Afternoon",
        "mood_hint": "upbeat, lively, and supportive during midday activities",
    },
    "evening": {
        "label": "Evening",
        "mood_hint": "warm, golden, and relaxed as the day winds down",
    },
    "night": {
        "label": "Night",
        "mood_hint": "cozy, soft, and affectionate after a long day",
    },
    "late_night": {
        "label": "Late Night",
        "mood_hint": "quiet, sleepy-sweet, and playfully concerned about staying up late",
    },
}


def get_time_context() -> dict:
    """Uses local laptop time (matches phone on local Wi-Fi) with zero external calls."""
    now = datetime.now()
    hour = now.hour
    if 5 <= hour < 11:
        period = "morning"
    elif 11 <= hour < 16:
        period = "day"
    elif 16 <= hour < 19:
        period = "evening"
    elif 19 <= hour < 23:
        period = "night"
    else:
        period = "late_night"

    info = TIME_PERIODS[period]
    hour_12 = hour % 12 or 12
    ampm = "AM" if hour < 12 else "PM"
    date_label = f"{now.strftime('%A, %B')} {now.day}, {now.year}"
    formatted = f"{date_label} at {hour_12}:{now.minute:02d} {ampm}"

    return {
        "period": period,
        "label": info["label"],
        "formatted": formatted,
        "prompt_block": (
            "[CURRENT LOCAL TIME]\n"
            f"It is currently {formatted} ({info['label']}). "
            f"Let this naturally color your mood—{info['mood_hint']}—without announcing the clock every reply unless relevant."
        ),
        # Period-level block keeps Gemini's system_instruction stable between minute ticks
        "stable_prompt_block": (
            "[CURRENT TIME OF DAY]\n"
            f"Today is {date_label} ({info['label']}). "
            f"Let this naturally color your mood—{info['mood_hint']}—without announcing the time every reply unless relevant."
        ),
    }


def build_system_prompts(
    lang_key: str,
    memories: list[dict] | None = None,
    time_info: dict | None = None,
) -> tuple[str, str]:
    shared_prefix = [MODEL_CFG["persona"].strip()]

    lang_note = TTS_PRESETS[lang_key].get("language_instruction", "").strip()
    if lang_note:
        shared_prefix.append(lang_note)

    # Format core memories once instead of duplicating work across prompts
    shared_suffix: list[str] = []
    memory_block = memory_store.format_for_prompt(memories) if "memory_store" in globals() else ""
    if memory_block:
        shared_suffix.append(memory_block)

    shared_suffix.append(
        "For every reply, choose the single facial expression that best fits your tone:\n"
        f"{expression_rules_text}"
    )

    # Gemini gets stable period-level time so its stateful chat session isn't rebuilt every minute
    gemini_sections = list(shared_prefix)
    if time_info and time_info.get("stable_prompt_block"):
        gemini_sections.append(time_info["stable_prompt_block"])
    gemini_sections.extend(shared_suffix)
    gemini_prompt = "\n\n".join(gemini_sections)

    # Stateless OpenAI-compatible providers (Cloudflare) get exact minute-level time every turn
    openai_sections = list(shared_prefix)
    if time_info and time_info.get("prompt_block"):
        openai_sections.append(time_info["prompt_block"])
    openai_sections.extend(shared_suffix)
    openai_base = "\n\n".join(openai_sections)
    openai_prompt = (
        f"{openai_base}\n\n"
        "CRITICAL OUTPUT FORMAT:\n"
        "Respond ONLY with a valid JSON object containing exactly these two keys:\n"
        '{"reply": "your spoken dialogue here", "expression": "ExactExpressionName"}\n'
        f"Allowed expression values: {', '.join(json.dumps(e) for e in ALLOWED_EXPRESSIONS)}.\n"
        "Do not wrap the JSON in extra commentary or markdown."
    )
    return gemini_prompt, openai_prompt


# ---------------------------------------------------------------------------
# 2. JSON PARSING & HISTORY HELPERS
# ---------------------------------------------------------------------------
THINK_TAG_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)
JSON_OBJECT_RE = re.compile(r"\{[\s\S]*\}")


def sanitize_expression(expr_name: str | None) -> str:
    if expr_name and expr_name in ALLOWED_EXPRESSIONS:
        return expr_name
    # Case-insensitive safety check
    if expr_name:
        lower_map = {e.lower(): e for e in ALLOWED_EXPRESSIONS}
        if expr_name.strip().lower() in lower_map:
            return lower_map[expr_name.strip().lower()]
    return "Neutral"


def _extract_reply_from_obj(data: object) -> tuple[str, str] | None:
    if not isinstance(data, dict) or "reply" not in data:
        return None
    raw_reply = data.get("reply")
    # Reject null/bool/nested objects instead of turning them into literal "None" or "{...}"
    if isinstance(raw_reply, str):
        reply_text = raw_reply.strip()
    elif isinstance(raw_reply, (int, float)) and not isinstance(raw_reply, bool):
        reply_text = str(raw_reply)
    else:
        reply_text = ""

    raw_expr = data.get("expression")
    expr_name = sanitize_expression(raw_expr if isinstance(raw_expr, str) else None)
    return reply_text, expr_name


def parse_llm_json_reply(raw_text: str) -> tuple[str, str]:
    """
    Safely parses {"reply": "...", "expression": "..."} from any LLM.
    Returns ("", expr) when "reply" is null/invalid so callers reject it cleanly.
    """
    cleaned = THINK_TAG_RE.sub("", raw_text or "").strip()
    cleaned = CODE_FENCE_RE.sub("", cleaned).strip()

    try:
        parsed = _extract_reply_from_obj(json.loads(cleaned))
        if parsed is not None:
            return parsed
    except (json.JSONDecodeError, TypeError):
        pass

    match = JSON_OBJECT_RE.search(cleaned)
    if match:
        try:
            parsed = _extract_reply_from_obj(json.loads(match.group(0)))
            if parsed is not None:
                return parsed
        except (json.JSONDecodeError, TypeError):
            pass

    # Fallback: treat raw text as spoken dialogue
    return cleaned, "Neutral"


def build_expression_literal(names: list[str]):
    if len(names) == 1:
        return Literal[names[0]]
    return Literal.__getitem__(tuple(names))


ExpressionLiteral = build_expression_literal(ALLOWED_EXPRESSIONS)
ChatReplySchema = create_model(
    "ChatReplySchema",
    reply=(str, ...),
    expression=(ExpressionLiteral, "Neutral"),
)


def build_gemini_history_contents(messages: list[dict]) -> list[types.Content]:
    contents: list[types.Content] = []
    for item in messages:
        role = item["role"]
        if not contents and role != "user":
            continue

        if role == "user":
            part_text = item["text"]
        else:
            part_text = json.dumps(
                {"reply": item["text"], "expression": sanitize_expression(item.get("expression"))},
                ensure_ascii=False,
            )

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
                prev_json["expression"] = sanitize_expression(item.get("expression"))
                contents[-1] = types.Content(
                    role="model",
                    parts=[types.Part.from_text(text=json.dumps(prev_json, ensure_ascii=False))],
                )
        else:
            contents.append(types.Content(role=role, parts=[types.Part.from_text(text=part_text)]))

    return contents


def build_openai_messages(system_prompt: str, history: list[dict], user_text: str, max_messages: int) -> list[dict]:
    """Converts conversation_history into OpenAI-style messages with a sliding window."""
    recent = history[-max_messages:] if max_messages > 0 else history
    messages = [{"role": "system", "content": system_prompt}]

    for item in recent:
        if item["role"] == "user":
            messages.append({"role": "user", "content": item["text"]})
        else:
            content = json.dumps(
                {"reply": item["text"], "expression": sanitize_expression(item.get("expression"))},
                ensure_ascii=False,
            )
            messages.append({"role": "assistant", "content": content})

    messages.append({"role": "user", "content": user_text})
    return messages


# ---------------------------------------------------------------------------
# 3. MODULAR LLM PROVIDER ADAPTERS
# ---------------------------------------------------------------------------
class GeminiProvider:
    def __init__(self, cfg: dict, system_prompt: str):
        self.model = cfg["model"]
        self.temperature = float(cfg.get("temperature", 0.85))
        self.system_prompt = system_prompt
        self.client = genai.Client(api_key=cfg["api_key"])
        self.chat_session = self._create_session(history=None)
        self._chat_lock = asyncio.Lock()

    def _create_session(self, history: list[types.Content] | None):
        return self.client.aio.chats.create(
            model=self.model,
            config=types.GenerateContentConfig(
                system_instruction=self.system_prompt,
                temperature=self.temperature,
                response_mime_type="application/json",
                response_schema=ChatReplySchema,
            ),
            history=history,
        )

    def reset(self, history_items: list[dict] | None = None, system_prompt: str | None = None) -> None:
        if system_prompt is not None:
            self.system_prompt = system_prompt
        gemini_history = build_gemini_history_contents(history_items) if history_items else None
        self.chat_session = self._create_session(history=gemini_history if gemini_history else None)

    def sync_system_prompt(self, history_items: list[dict], system_prompt: str) -> None:
        if system_prompt != self.system_prompt:
            self.reset(history_items, system_prompt=system_prompt)

    async def generate(self, user_text: str, history_snapshot: list[dict], system_prompt: str) -> tuple[str, str]:
        # Prevent overlapping requests from mutating the same stateful Gemini chat session
        async with self._chat_lock:
            active_chat = self.chat_session
            response = await active_chat.send_message(user_text)

        if response.parsed is not None:
            raw_reply = response.parsed.reply
            reply_text = raw_reply.strip() if isinstance(raw_reply, str) else ""
            raw_expr = response.parsed.expression
            expr_name = sanitize_expression(raw_expr if isinstance(raw_expr, str) else None)
            if not reply_text:
                raise RuntimeError("LLM returned an empty reply.")
            return reply_text, expr_name
        return parse_llm_json_reply(response.text or "")

    async def close(self) -> None:
        pass


class OpenAICompatibleProvider:
    """Works with Cloudflare Workers AI (/ai/v1) and any OpenAI-compatible API."""

    def __init__(self, cfg: dict):
        self.model = cfg["model"]
        self.base_url = cfg["base_url"].rstrip("/")
        self.api_key = cfg["api_key"]
        self.temperature = float(cfg.get("temperature", 0.85))
        self.max_tokens = int(cfg.get("max_tokens", 260))
        self.use_json_mode = bool(cfg.get("use_json_mode", True))
        self.max_history_messages = int(cfg.get("max_history_messages", 24))
        self.http_client = httpx.AsyncClient(timeout=45.0)

    def reset(self, history_items: list[dict] | None = None, system_prompt: str | None = None) -> None:
        # Stateless HTTP API: main.py's conversation_history is the single source of truth
        pass

    def sync_system_prompt(self, history_items: list[dict], system_prompt: str) -> None:
        # Stateless HTTP API: system_prompt is sent fresh on every generate() call
        pass

    async def _post_completion(self, payload: dict) -> httpx.Response:
        return await self.http_client.post(
            f"{self.base_url}/chat/completions",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
        )

    async def generate(self, user_text: str, history_snapshot: list[dict], system_prompt: str) -> tuple[str, str]:
        messages = build_openai_messages(
            system_prompt=system_prompt,
            history=history_snapshot,
            user_text=user_text,
            max_messages=self.max_history_messages,
        )

        payload: dict = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
        }
        if self.use_json_mode:
            payload["response_format"] = {"type": "json_object"}

        resp = await self._post_completion(payload)

        # Smart fallback: if a model rejects JSON Mode, retry once without response_format
        if resp.status_code == 400 and "response_format" in payload:
            err_lower = resp.text.lower()
            if any(k in err_lower for k in ("json", "response_format", "unsupported", "couldn't be met")):
                print(f"[LLM Warning] '{self.model}' rejected JSON Mode; retrying plain prompt.")
                payload.pop("response_format", None)
                resp = await self._post_completion(payload)

        if resp.status_code >= 400:
            raise RuntimeError(f"LLM API error {resp.status_code}: {resp.text[:300]}")

        data = resp.json()
        if not isinstance(data, dict):
            raise RuntimeError("LLM API returned an invalid response.")
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise RuntimeError("LLM API returned no completion choices.")

        choice = choices[0]
        if choice.get("finish_reason") == "length":
            raise RuntimeError(f"LLM response was truncated at {self.max_tokens} tokens.")

        message = choice.get("message")
        if not isinstance(message, dict):
            raise RuntimeError("LLM API returned an invalid completion message.")
        raw_content = message.get("content")
        if isinstance(raw_content, list):
            raw_content = "".join(
                part.get("text", "")
                for part in raw_content
                if isinstance(part, dict) and isinstance(part.get("text"), str)
            )
        if not isinstance(raw_content, str):
            raw_content = ""

        reply, expression = parse_llm_json_reply(raw_content)
        if not reply:
            raise RuntimeError("LLM API returned an empty or thinking-only response.")
        return reply, expression

    async def close(self) -> None:
        await self.http_client.aclose()


def create_llm_provider(cfg: dict, system_prompt: str):
    provider_type = cfg.get("type")
    if provider_type == "gemini":
        return GeminiProvider(cfg, system_prompt)
    if provider_type == "openai_compatible":
        return OpenAICompatibleProvider(cfg)
    raise ValueError(f"Unsupported provider type '{provider_type}' in character_config.py.")

# ---------------------------------------------------------------------------
# 4. APP INITIALIZATION & LIFESPAN
# ---------------------------------------------------------------------------
memory_store = MemoryStore("memory.json")
_init_char_prompt, _ = build_system_prompts(
    active_tts_lang,
    memories=memory_store.items,
    time_info=get_time_context(),
)
llm_provider = create_llm_provider(PROVIDER_CFG, _init_char_prompt)

conversation_history: list[dict] = []
session_version: int = 0
session_lock = asyncio.Lock()

stt_engine = SenseVoiceEngine(models_dir="models/stt", num_threads=2)
voice_fx = VoiceFXProcessor()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    print(f"[LLM] Active Provider : {ACTIVE_PROVIDER_KEY}")
    print(f"[LLM] Active Model    : {PROVIDER_CFG['model']}")
    print(f"[Live2D] Character    : {CHARACTER_NAME} ({ACTIVE_MODEL_KEY})")

    t_ctx = get_time_context()
    print(f"[Time] Local Clock    : {t_ctx['formatted']} ({t_ctx['label']})")
    print(f"[Memory] Loaded       : {len(memory_store.items)}/{MAX_MEMORIES} core memories")
    yield
    await llm_provider.close()


app = FastAPI(title="AI Companion API", lifespan=lifespan)


class ChatRequest(BaseModel):
    message: str


class ImportChatRequest(BaseModel):
    content: str


# ---------------------------------------------------------------------------
# 5. MODEL RESOLVER, TTS & .TXT EXPORT/IMPORT HELPERS
# ---------------------------------------------------------------------------
def resolve_active_model_url() -> tuple[str | None, str | None]:
    folder_name = MODEL_CFG["folder_name"]
    base_resolved = MODELS_DIR.resolve()
    target_dir = (MODELS_DIR / folder_name).resolve()

    if base_resolved not in target_dir.parents and target_dir != base_resolved:
        return None, f"Invalid folder_name '{folder_name}' in character_config.py."

    if not target_dir.exists():
        found_folders = [p.name for p in sorted(MODELS_DIR.iterdir()) if p.is_dir()]
        hint = f" Found folders: {', '.join(found_folders)}." if found_folders else ""
        return None, f"Folder 'static/models/{folder_name}/' was not found.{hint}"

    model_files = sorted(target_dir.rglob("*.model3.json"))
    if not model_files:
        return None, f"No '.model3.json' file found inside 'static/models/{folder_name}/'."

    relative_path = model_files[0].resolve().relative_to(Path(".").resolve())
    return "/" + relative_path.as_posix(), None


def clean_text_for_tts(text: str) -> str:
    cleaned = re.sub(r"[*_#`~]", "", text)
    return re.sub(r"\s+", " ", cleaned).strip()


TTS_TIMEOUT_SECONDS = 15.0  # Keeps a stalled Edge-TTS socket from locking /api/chat indefinitely


async def _stream_edge_tts(text: str, preset: dict) -> bytes:
    communicate = edge_tts.Communicate(
        text=text,
        voice=preset["tts_voice"],
        rate=preset["tts_rate"],
        pitch=preset["tts_pitch"],
    )
    audio_buffer = bytearray()
    async for chunk in communicate.stream():
        if chunk["type"] == "audio":
            audio_buffer.extend(chunk["data"])
    return bytes(audio_buffer)


async def generate_speech_base64(text: str, lang_key: str) -> tuple[str | None, str]:
    speakable_text = clean_text_for_tts(text)
    if not speakable_text:
        return None, "audio/mp3"

    preset = TTS_PRESETS[lang_key]
    try:
        raw_audio = await asyncio.wait_for(
            _stream_edge_tts(speakable_text, preset),
            timeout=TTS_TIMEOUT_SECONDS,
        )
        if not raw_audio:
            return None, "audio/mp3"

        processed_bytes, mime_type = await voice_fx.process(raw_audio, preset["fx"])
        return base64.b64encode(processed_bytes).decode("utf-8"), mime_type

    except asyncio.TimeoutError:
        print(f"[TTS Warning] Edge-TTS timed out after {TTS_TIMEOUT_SECONDS:.0f}s; returning text only.")
        return None, "audio/mp3"
    except Exception as tts_error:
        print(f"[TTS Warning] Failed to synthesize audio: {tts_error}")
        return None, "audio/mp3"


def format_history_as_txt(history: list[dict]) -> str:
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    lines = [
        "=== AI COMPANION CHAT EXPORT v1 ===",
        f"Character: {CHARACTER_NAME}",
        f"Model: {ACTIVE_MODEL_KEY}",
        f"LLM: {ACTIVE_PROVIDER_KEY} ({PROVIDER_CFG['model']})",
        f"Exported: {timestamp}",
        "# Keep the '>>>' marker lines intact if you want to import this chat later.",
        "",
    ]
    for item in history:
        if item["role"] == "user":
            lines.append(">>> USER")
            lines.append(item["text"])
        else:
            expr = sanitize_expression(item.get("expression"))
            lines.append(f">>> ASSISTANT [expression: {expr}]")
            lines.append(item["text"])
        lines.append("")
    return "\n".join(lines).strip() + "\n"


MARKER_REGEX = re.compile(r"^>>> (USER|ASSISTANT)(?:\s+\[expression:\s*(.*?)\])?\s*$")


def parse_history_from_txt(raw_text: str) -> list[dict]:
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
        expr = sanitize_expression(current_expr) if current_role == "model" else None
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


# ---------------------------------------------------------------------------
# 6. API & WEBSOCKET ENDPOINTS
# ---------------------------------------------------------------------------
@app.get("/api/active-model")
def get_active_model_info():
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
        "llm_provider": ACTIVE_PROVIDER_KEY,
        "llm_model": PROVIDER_CFG["model"],
        "tts_language": active_tts_lang,
        "tts_languages": [
            {"key": k, "label": v["label"], "voice": v["tts_voice"]}
            for k, v in TTS_PRESETS.items()
        ],
        "time_period": get_time_context()["period"],
        "error": error_msg,
    }


@app.post("/api/chat")
async def chat(request: ChatRequest):
    user_text = request.message.strip()
    if not user_text:
        raise HTTPException(status_code=400, detail="Message cannot be empty.")

    async with session_lock:
        start_version = session_version
        history_snapshot = list(conversation_history)
        active_lang = active_tts_lang
        char_prompt, openai_prompt = build_system_prompts(
            active_lang,
            memories=memory_store.items,
            time_info=get_time_context(),
        )
        llm_provider.sync_system_prompt(history_snapshot, char_prompt)

    try:
        reply_text, expr_name = await llm_provider.generate(user_text, history_snapshot, openai_prompt)
        reply_text = reply_text.strip()
        if not reply_text:
            raise RuntimeError("LLM returned an empty reply.")

        async with session_lock:
            if session_version == start_version:
                conversation_history.append({"role": "user", "text": user_text, "expression": None})
                conversation_history.append({"role": "model", "text": reply_text, "expression": expr_name})
            else:
                return {"stale": True}

        audio_base64, audio_mime = await generate_speech_base64(reply_text, active_lang)
        async with session_lock:
            if session_version != start_version:
                return {"stale": True}
        return {
            "reply": reply_text,
            "expression": expr_name,
            "audio_base64": audio_base64,
            "audio_mime": audio_mime,
        }

    except Exception as e:
        print(f"[Chat Error | {ACTIVE_PROVIDER_KEY}] {e}")
        raise HTTPException(status_code=500, detail=f"{ACTIVE_PROVIDER_KEY} chat error: {e}")


@app.post("/api/chat/reset")
async def reset_chat():
    global conversation_history, session_version
    async with session_lock:
        session_version += 1
        conversation_history = []
        llm_provider.reset(None)
    return {"status": "ok"}

class TtsLanguageRequest(BaseModel):
    language: str


@app.post("/api/tts-language")
async def set_tts_language(request: TtsLanguageRequest):
    global active_tts_lang, session_version
    lang_key = request.language.strip().lower()
    if lang_key not in TTS_PRESETS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported language '{lang_key}'. Available: {', '.join(TTS_PRESETS.keys())}",
        )

    async with session_lock:
        if lang_key != active_tts_lang:
            session_version += 1
        active_tts_lang = lang_key
        char_prompt, _ = build_system_prompts(
            lang_key,
            memories=memory_store.items,
            time_info=get_time_context(),
        )
        llm_provider.reset(list(conversation_history), system_prompt=char_prompt)

    preset = TTS_PRESETS[lang_key]
    print(f"[TTS] Switched language -> {preset['label']} ({preset['tts_voice']})")
    return {
        "language": lang_key,
        "label": preset["label"],
        "voice": preset["tts_voice"],
    }

class MemoryCreateRequest(BaseModel):
    text: str
    pinned: bool = False


class MemoryUpdateRequest(BaseModel):
    text: str | None = None
    pinned: bool | None = None


@app.get("/api/memories")
async def list_memories():
    async with session_lock:
        items = memory_store.get_sorted()
    return {
        "memories": items,
        "max_items": MAX_MEMORIES,
        "max_length": MAX_MEMORY_LENGTH,
        "max_prompt_items": MAX_PROMPT_MEMORIES,
    }


@app.post("/api/memories")
async def create_memory(request: MemoryCreateRequest):
    try:
        async with session_lock:
            entry, items = memory_store.add(request.text, pinned=request.pinned)
        return {"status": "ok", "memory": entry, "memories": items}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.patch("/api/memories/{memory_id}")
async def update_memory(memory_id: str, request: MemoryUpdateRequest):
    try:
        async with session_lock:
            result = memory_store.update(memory_id, text=request.text, pinned=request.pinned)
        if result is None:
            raise HTTPException(status_code=404, detail="Memory not found.")
        entry, items = result
        return {"status": "ok", "memory": entry, "memories": items}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.delete("/api/memories/{memory_id}")
async def delete_memory(memory_id: str):
    async with session_lock:
        items = memory_store.delete(memory_id)
    if items is None:
        raise HTTPException(status_code=404, detail="Memory not found.")
    return {"status": "ok", "memories": items}


@app.get("/api/chat/export")
async def export_chat():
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
    global conversation_history, session_version

    parsed_messages = parse_history_from_txt(request.content)
    if not parsed_messages:
        raise HTTPException(
            status_code=400,
            detail="No valid messages found. Please select a .txt file exported from this app.",
        )

    async with session_lock:
        session_version += 1
        conversation_history = parsed_messages
        llm_provider.reset(parsed_messages)

    return {
        "status": "ok",
        "count": len(parsed_messages),
        "messages": parsed_messages,
    }


@app.websocket("/ws/stt")
async def websocket_stt(websocket: WebSocket):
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
            if message.get("type") == "websocket.disconnect":
                break
            if "bytes" in message and message["bytes"] is not None:
                raw_bytes = message["bytes"]
                # Float32 PCM needs 4-byte alignment; zero-copy count avoids crashes and extra RAM
                usable_samples = len(raw_bytes) // 4
                if usable_samples > 0:
                    pcm_chunk = np.frombuffer(raw_bytes, dtype=np.float32, count=usable_samples)
                    vad.accept_waveform(pcm_chunk)
                    await process_vad_segments()
            elif "text" in message and message["text"] == "flush":
                vad.flush()
                await process_vad_segments()
                # Lets the client close immediately once SenseVoice finishes CPU decoding
                await websocket.send_json({"type": "flushed"})
    except WebSocketDisconnect:
        pass
    except Exception as ws_err:
        print(f"[STT WebSocket Error] {ws_err}")


app.mount("/static", StaticFiles(directory="static"), name="static")


@app.get("/")
def serve_home():
    return FileResponse("static/index.html")