import asyncio
import struct
import json
import re
import gc
import sys
import time
import uuid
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
    DEBUG_LLM_LOGS,
    TTS_PRESETS,
    VOICE_TONE_LIMITS,
    VOICE_TONE_PRESETS,
    get_active_model_config,
    get_active_provider_config,
)
from stt_engine import SenseVoiceEngine
from voice_fx import VoiceFXProcessor
from memory_store import MAX_MEMORIES, MAX_MEMORY_LENGTH, MAX_PROMPT_MEMORIES, MemoryStore
from journal_store import (
    MAX_ENTRIES as MAX_JOURNAL_ENTRIES,
    MAX_PROMPT_ENTRIES as MAX_JOURNAL_PROMPT_ENTRIES,
    MAX_SUMMARY_LENGTH as MAX_JOURNAL_SUMMARY_LENGTH,
    MAX_TITLE_LENGTH as MAX_JOURNAL_TITLE_LENGTH,
    JournalStore,
)
from settings_store import SETTING_SPECS, SettingsStore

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

ALLOWED_TONES: list[str] = list(VOICE_TONE_PRESETS.keys()) or ["neutral"]
if "neutral" not in ALLOWED_TONES:
    ALLOWED_TONES.insert(0, "neutral")

tone_rules_text = "\n".join(
    f'- "{name}" when {cfg["desc"]}' for name, cfg in VOICE_TONE_PRESETS.items()
)


def make_msg_id() -> str:
    """Short unique ID tying each UI bubble directly to conversation_history."""
    return uuid.uuid4().hex[:8]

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
    journal_entries: list[dict] | None = None,
) -> tuple[str, str]:
    shared_prefix = [MODEL_CFG["persona"].strip()]

    lang_note = TTS_PRESETS[lang_key].get("language_instruction", "").strip()
    if lang_note:
        shared_prefix.append(lang_note)

    # Format core memories and top diary slots once per turn
    shared_suffix: list[str] = []
    memory_block = memory_store.format_for_prompt(memories) if "memory_store" in globals() else ""
    if memory_block:
        shared_suffix.append(memory_block)

    journal_block = journal_store.format_for_prompt(journal_entries) if "journal_store" in globals() else ""
    if journal_block:
        shared_suffix.append(journal_block)

    shared_suffix.append(
        "For every reply, choose the single facial expression that best fits your tone:\n"
        f"{expression_rules_text}\n\n"
        "Also choose the single vocal tone that best fits how your line sounds out loud:\n"
        f"{tone_rules_text}"
    )

    # Gemini gets stable period-level time so its stateful session isn't rebuilt every minute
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
        "Respond ONLY with a valid JSON object containing exactly these three keys:\n"
        '{"reply": "your spoken dialogue here", "expression": "ExactExpressionName", "tone": "exact_tone_name"}\n'
        f"Allowed expression values: {', '.join(json.dumps(e) for e in ALLOWED_EXPRESSIONS)}.\n"
        f"Allowed tone values: {', '.join(json.dumps(t) for t in ALLOWED_TONES)}.\n"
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

def sanitize_tone(tone_name: str | None) -> str:
    if isinstance(tone_name, str):
        candidate = tone_name.strip().lower()
        if candidate in VOICE_TONE_PRESETS:
            return candidate
    return "neutral"


def _extract_reply_from_obj(data: object) -> tuple[str, str, str] | None:
    if not isinstance(data, dict) or "reply" not in data:
        return None
    raw_reply = data.get("reply")
    if isinstance(raw_reply, str):
        reply_text = raw_reply.strip()
    elif isinstance(raw_reply, (int, float)) and not isinstance(raw_reply, bool):
        reply_text = str(raw_reply)
    else:
        reply_text = ""

    raw_expr = data.get("expression")
    raw_tone = data.get("tone")
    expr_name = sanitize_expression(raw_expr if isinstance(raw_expr, str) else None)
    tone_name = sanitize_tone(raw_tone if isinstance(raw_tone, str) else None)
    return reply_text, expr_name, tone_name


def parse_llm_json_reply(raw_text: str) -> tuple[str, str, str]:
    """
    Safely parses {"reply", "expression", "tone"} from any LLM.
    Returns ("", expr, tone) when "reply" is null/invalid so callers reject it cleanly.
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

    return cleaned, "Neutral", "neutral"

def build_expression_literal(names: list[str]):
    if len(names) == 1:
        return Literal[names[0]]
    return Literal.__getitem__(tuple(names))


ExpressionLiteral = build_expression_literal(ALLOWED_EXPRESSIONS)
ToneLiteral = build_expression_literal(ALLOWED_TONES)
ChatReplySchema = create_model(
    "ChatReplySchema",
    reply=(str, ...),
    expression=(ExpressionLiteral, "Neutral"),
    tone=(ToneLiteral, "neutral"),
)
JournalRecapSchema = create_model(
    "JournalRecapSchema",
    title=(str, ...),
    summary=(str, ...),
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
                {
                    "reply": item["text"],
                    "expression": sanitize_expression(item.get("expression")),
                    "tone": sanitize_tone(item.get("tone")),
                },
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
                prev_json["tone"] = sanitize_tone(item.get("tone"))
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
                {
                    "reply": item["text"],
                    "expression": sanitize_expression(item.get("expression")),
                    "tone": sanitize_tone(item.get("tone")),
                },
                ensure_ascii=False,
            )
            messages.append({"role": "assistant", "content": content})

    messages.append({"role": "user", "content": user_text})
    return messages

# ---------------------------------------------------------------------------
# 2B. OPTIONAL CLI DEBUG LOGGER (Controlled by DEBUG_LLM_LOGS)
# ---------------------------------------------------------------------------
def is_debug_llm_logs() -> bool:
    """Reads the live Tuner override when initialized; falls back to character_config.py."""
    if "settings_store" in globals():
        return bool(settings_store.get("debug_llm_logs"))
    return bool(DEBUG_LLM_LOGS)

def _safe_cli_print(text: str) -> None:
    """Prints immediately to Windows CMD without crashing on JP/emoji characters."""
    try:
        print(text, flush=True)
    except UnicodeEncodeError:
        enc = sys.stdout.encoding or "utf-8"
        safe = text.encode(enc, errors="replace").decode(enc, errors="replace")
        print(safe, flush=True)


def _log_llm_request(
    label: str,
    provider_name: str,
    model: str,
    messages: list[dict],
    extra: str = "",
) -> None:
    """Dumps the full system prompt, history window, and current user input."""
    if not is_debug_llm_logs():
        return
    header = f"========== LLM REQUEST [{label}] | {provider_name} ({model})"
    if extra:
        header += f" | {extra}"
    header += " =========="

    lines = [header]
    last_idx = len(messages) - 1
    for i, msg in enumerate(messages):
        role = str(msg.get("role", "unknown")).upper()
        content = str(msg.get("content", ""))
        if i == 0 and role == "SYSTEM":
            tag = "[SYSTEM PROMPT: persona + lang + time + memory + diary + rules]"
        elif i == last_idx and role == "USER":
            tag = "[USER PROMPT]"
        else:
            tag = f"[HISTORY #{i} | {role}]"
        lines.append(f"\n--- {tag} ---")
        lines.append(content)
    lines.append("=" * len(header))
    _safe_cli_print("\n".join(lines))


def _log_llm_response(
    label: str,
    provider_name: str,
    model: str,
    raw_text: str,
    elapsed_ms: float,
    parsed_summary: str = "",
    usage: dict | None = None,
    finish_reason: str | None = None,
) -> None:
    """Dumps the exact raw LLM reply (before <think>/fence stripping) plus metadata."""
    if not is_debug_llm_logs():
        return
    meta = [f"{elapsed_ms:.0f} ms"]
    if finish_reason:
        meta.append(f"finish={finish_reason}")
    if isinstance(usage, dict):
        total = usage.get("total_tokens")
        if total is not None:
            meta.append(
                f"tokens={usage.get('prompt_tokens')}+{usage.get('completion_tokens')}={total}"
            )

    header = f"---------- LLM RESPONSE [{label}] | {provider_name} ({model}) | {', '.join(meta)} ----------"
    lines = [header, raw_text if raw_text else "<EMPTY>"]
    if parsed_summary:
        lines.append(f"--- [PARSED] {parsed_summary}")
    lines.append("-" * len(header))
    _safe_cli_print("\n".join(lines))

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

    def apply_runtime_settings(self, temperature: float, max_history_messages: int) -> None:
        # Applies on the next session reset/rebuild (stateless Cloudflare applies immediately)
        self.temperature = float(temperature)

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

    async def generate(self, user_text: str, history_snapshot: list[dict], system_prompt: str) -> tuple[str, str, str]:
        # Prevent overlapping requests from mutating the same stateful Gemini chat session
        async with self._chat_lock:
            if is_debug_llm_logs():
                debug_messages = [{"role": "system", "content": self.system_prompt}]
                for item in history_snapshot:
                    if item["role"] == "user":
                        debug_messages.append({"role": "user", "content": item["text"]})
                    else:
                        debug_messages.append({
                            "role": "assistant",
                            "content": json.dumps(
                                {
                                    "reply": item["text"],
                                    "expression": sanitize_expression(item.get("expression")),
                                    "tone": sanitize_tone(item.get("tone")),
                                },
                                ensure_ascii=False,
                            ),
                        })
                debug_messages.append({"role": "user", "content": user_text})
                _log_llm_request(
                    "CHAT",
                    "gemini",
                    self.model,
                    debug_messages,
                    extra=f"temp={self.temperature}",
                )

            t0 = time.perf_counter()
            active_chat = self.chat_session
            response = await active_chat.send_message(user_text)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0

        try:
            raw_text = response.text or ""
        except Exception:
            raw_text = ""

        if response.parsed is not None:
            raw_reply = response.parsed.reply
            reply_text = raw_reply.strip() if isinstance(raw_reply, str) else ""
            raw_expr = response.parsed.expression
            raw_tone = response.parsed.tone
            expr_name = sanitize_expression(raw_expr if isinstance(raw_expr, str) else None)
            tone_name = sanitize_tone(raw_tone if isinstance(raw_tone, str) else None)
        else:
            reply_text, expr_name, tone_name = parse_llm_json_reply(raw_text)

        if is_debug_llm_logs():
            usage_info = None
            um = getattr(response, "usage_metadata", None)
            if um is not None:
                usage_info = {
                    "prompt_tokens": getattr(um, "prompt_token_count", None),
                    "completion_tokens": getattr(um, "candidates_token_count", None),
                    "total_tokens": getattr(um, "total_token_count", None),
                }
            _log_llm_response(
                "CHAT",
                "gemini",
                self.model,
                raw_text,
                elapsed_ms,
                parsed_summary=f"expr={expr_name} | tone={tone_name} | reply={reply_text!r}",
                usage=usage_info,
            )

        if not reply_text:
            raise RuntimeError("LLM returned an empty reply.")
        return reply_text, expr_name, tone_name

    async def generate_raw(self, system_prompt: str, user_text: str, max_tokens: int = 300) -> str:
        """Stateless one-off call (used for diary recaps) so chat_session stays untouched."""
        if is_debug_llm_logs():
            _log_llm_request(
                "DIARY RECAP",
                "gemini",
                self.model,
                [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_text},
                ],
                extra=f"max_tokens={max_tokens}",
            )

        t0 = time.perf_counter()
        response = await self.client.aio.models.generate_content(
            model=self.model,
            contents=user_text,
            config=types.GenerateContentConfig(
                system_instruction=system_prompt,
                max_output_tokens=max_tokens,
                response_mime_type="application/json",
                response_schema=JournalRecapSchema,
            ),
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        try:
            raw_text = response.text or ""
        except Exception:
            raw_text = ""
        if not raw_text and response.parsed is not None:
            raw_text = json.dumps(
                {"title": response.parsed.title, "summary": response.parsed.summary},
                ensure_ascii=False,
            )

        if is_debug_llm_logs():
            usage_info = None
            um = getattr(response, "usage_metadata", None)
            if um is not None:
                usage_info = {
                    "prompt_tokens": getattr(um, "prompt_token_count", None),
                    "completion_tokens": getattr(um, "candidates_token_count", None),
                    "total_tokens": getattr(um, "total_token_count", None),
                }
            _log_llm_response("DIARY RECAP", "gemini", self.model, raw_text, elapsed_ms, usage=usage_info)

        return raw_text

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
    
    def apply_runtime_settings(self, temperature: float, max_history_messages: int) -> None:
        self.temperature = float(temperature)
        self.max_history_messages = int(max_history_messages)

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

    async def generate(self, user_text: str, history_snapshot: list[dict], system_prompt: str) -> tuple[str, str, str]:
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

        # Log before sending so the prompt is still visible if the API times out or errors
        if is_debug_llm_logs():
            _log_llm_request(
                "CHAT",
                ACTIVE_PROVIDER_KEY,
                self.model,
                messages,
                extra=f"json_mode={self.use_json_mode}, max_tokens={self.max_tokens}, temp={self.temperature}",
            )

        t0 = time.perf_counter()
        resp = await self._post_completion(payload)

        # Smart fallback: if a model rejects JSON Mode, retry once without response_format
        if resp.status_code == 400 and "response_format" in payload:
            err_lower = resp.text.lower()
            if any(k in err_lower for k in ("json", "response_format", "unsupported", "couldn't be met")):
                print(f"[LLM Warning] '{self.model}' rejected JSON Mode; retrying plain prompt.")
                payload.pop("response_format", None)
                resp = await self._post_completion(payload)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        if resp.status_code >= 400:
            raise RuntimeError(f"LLM API error {resp.status_code}: {resp.text[:300]}")

        data = resp.json()
        if not isinstance(data, dict):
            raise RuntimeError("LLM API returned an invalid response.")
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise RuntimeError("LLM API returned no completion choices.")

        choice = choices[0]
        finish_reason = choice.get("finish_reason")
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

        usage = data.get("usage") if isinstance(data.get("usage"), dict) else None
        if finish_reason == "length":
            _log_llm_response(
                "CHAT",
                ACTIVE_PROVIDER_KEY,
                self.model,
                raw_content,
                elapsed_ms,
                parsed_summary="<TRUNCATED>",
                usage=usage,
                finish_reason=finish_reason,
            )
            raise RuntimeError(f"LLM response was truncated at {self.max_tokens} tokens.")

        reply, expression, tone = parse_llm_json_reply(raw_content)
        _log_llm_response(
            "CHAT",
            ACTIVE_PROVIDER_KEY,
            self.model,
            raw_content,
            elapsed_ms,
            parsed_summary=f"expr={expression} | tone={tone} | reply={reply!r}",
            usage=usage,
            finish_reason=finish_reason,
        )
        if not reply:
            raise RuntimeError("LLM API returned an empty or thinking-only response.")
        return reply, expression, tone

    async def generate_raw(self, system_prompt: str, user_text: str, max_tokens: int = 300) -> str:
        """Stateless completion reusing the shared HTTPX client (used for diary recaps)."""
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_text},
        ]
        payload: dict = {
            "model": self.model,
            "messages": messages,
            "temperature": 0.4,
            "max_tokens": max_tokens,
        }
        if self.use_json_mode:
            payload["response_format"] = {"type": "json_object"}

        if is_debug_llm_logs():
            _log_llm_request(
                "DIARY RECAP",
                ACTIVE_PROVIDER_KEY,
                self.model,
                messages,
                extra=f"json_mode={self.use_json_mode}, max_tokens={max_tokens}",
            )

        t0 = time.perf_counter()
        resp = await self._post_completion(payload)
        if resp.status_code == 400 and "response_format" in payload:
            err_lower = resp.text.lower()
            if any(k in err_lower for k in ("json", "response_format", "unsupported", "couldn't be met")):
                payload.pop("response_format", None)
                resp = await self._post_completion(payload)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        if resp.status_code >= 400:
            raise RuntimeError(f"LLM API error {resp.status_code}: {resp.text[:300]}")

        data = resp.json()
        choices = data.get("choices") if isinstance(data, dict) else None
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise RuntimeError("LLM API returned no recap choices.")
        message = choices[0].get("message")
        if not isinstance(message, dict):
            raise RuntimeError("LLM API returned an invalid recap message.")
        raw_content = message.get("content")
        if isinstance(raw_content, list):
            raw_content = "".join(
                part.get("text", "")
                for part in raw_content
                if isinstance(part, dict) and isinstance(part.get("text"), str)
            )
        raw_text = raw_content if isinstance(raw_content, str) else ""

        usage = data.get("usage") if isinstance(data.get("usage"), dict) else None
        _log_llm_response(
            "DIARY RECAP",
            ACTIVE_PROVIDER_KEY,
            self.model,
            raw_text,
            elapsed_ms,
            usage=usage,
            finish_reason=choices[0].get("finish_reason"),
        )
        return raw_text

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
journal_store = JournalStore("journal.json")

DEFAULT_SETTINGS = {
    "rate_offset": 0,
    "pitch_offset": 0,
    "vad_min_silence": 0.65,
    "temperature": float(PROVIDER_CFG.get("temperature", 0.7)),
    "max_history_messages": int(PROVIDER_CFG.get("max_history_messages", 12)),
    "debug_llm_logs": bool(DEBUG_LLM_LOGS),
    "stt_enabled": False,
}

settings_store = SettingsStore("user_settings.json", defaults=DEFAULT_SETTINGS)

# ---------------------------------------------------------------------------
# LAZY STT ENGINE CONTROLLER (Load/unload SenseVoiceSmall on demand)
# ---------------------------------------------------------------------------
stt_engine: SenseVoiceEngine | None = None
stt_lock = asyncio.Lock()            # Guards ONNX inference vs unload/load
stt_toggle_lock = asyncio.Lock()     # Prevents rapid ON/OFF clicks from racing
active_stt_sockets: set[WebSocket] = set()
stt_is_switching = False


async def load_stt_engine() -> None:
    """Loads SenseVoiceSmall off the event loop so chat stays responsive."""
    global stt_engine, stt_is_switching
    async with stt_lock:
        if stt_engine is not None:
            return
        stt_is_switching = True
        try:
            print("[STT] Loading SenseVoiceSmall model into RAM...")
            engine = await asyncio.to_thread(SenseVoiceEngine)
            stt_engine = engine
            print("[STT] SenseVoiceSmall is ready.")
        finally:
            stt_is_switching = False


async def unload_stt_engine() -> None:
    """Closes active mic sockets, drops model references, and frees RAM."""
    global stt_engine, stt_is_switching
    # Close open /ws/stt sockets first so they exit receive() cleanly
    sockets_to_close = list(active_stt_sockets)
    active_stt_sockets.clear()
    for ws in sockets_to_close:
        try:
            await ws.close(code=1000, reason="STT disabled")
        except Exception:
            pass

    # Waiting on stt_lock ensures no thread is mid-decode before freeing ONNX
    async with stt_lock:
        if stt_engine is None:
            return
        stt_is_switching = True
        try:
            old_engine = stt_engine
            stt_engine = None
            del old_engine
            gc.collect()
            print("[STT] Unloaded SenseVoiceSmall (chat-only mode).")
        finally:
            stt_is_switching = False


async def transcribe_with_lock(samples) -> str:
    """Runs STT safely so unloading cannot free the model mid-transcription."""
    async with stt_lock:
        engine = stt_engine
        if engine is None or not settings_store.get("stt_enabled"):
            return ""
        return await asyncio.to_thread(engine.transcribe_samples, samples)

_init_char_prompt, _ = build_system_prompts(
    active_tts_lang,
    memories=memory_store.items,
    time_info=get_time_context(),
    journal_entries=journal_store.items,
)
llm_provider = create_llm_provider(PROVIDER_CFG, _init_char_prompt)
llm_provider.apply_runtime_settings(
    settings_store.get("temperature"),
    settings_store.get("max_history_messages"),
)

conversation_history: list[dict] = []
session_version: int = 0
session_lock = asyncio.Lock()

voice_fx = VoiceFXProcessor()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    print(f"[LLM] Active Provider : {ACTIVE_PROVIDER_KEY}")
    print(f"[LLM] Active Model    : {PROVIDER_CFG['model']}")
    print(f"[Live2D] Character    : {CHARACTER_NAME} ({ACTIVE_MODEL_KEY})")

    t_ctx = get_time_context()
    print(f"[Time] Local Clock    : {t_ctx['formatted']} ({t_ctx['label']})")
    print(f"[Memory] Loaded       : {len(memory_store.items)}/{MAX_MEMORIES} core memories")
    print(f"[Journal] Loaded      : {len(journal_store.items)}/{MAX_JOURNAL_ENTRIES} diary entries")
    print(f"[Debug] LLM CLI Logs  : {'ON' if is_debug_llm_logs() else 'OFF'}")
    if settings_store.get("stt_enabled"):
        await load_stt_engine()
    else:
        print("[STT] Disabled in settings (chat-only mode; model not loaded).")
    yield
    await unload_stt_engine()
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


EDGE_VALUE_RE = re.compile(r"^([+-]?\d+)\s*(%|Hz)$", re.IGNORECASE)


def _shift_edge_param(base_val: str, delta: int, unit: str, low: int, high: int) -> str:
    match = EDGE_VALUE_RE.match(str(base_val or "").strip())
    base_num = int(match.group(1)) if match else 0
    clamped = max(low, min(high, base_num + int(delta)))
    return f"{clamped:+d}{unit}"


def resolve_tts_settings(lang_key: str, tone_key: str = "neutral") -> tuple[str, str, str, str, dict]:
    """Merges universal tone deltas onto the active language preset without mutating config."""
    preset = TTS_PRESETS[lang_key]
    tone_cfg = VOICE_TONE_PRESETS.get(sanitize_tone(tone_key), VOICE_TONE_PRESETS["neutral"])

    user_rate_offset = int(settings_store.get("rate_offset")) if "settings_store" in globals() else 0
    user_pitch_offset = int(settings_store.get("pitch_offset")) if "settings_store" in globals() else 0

    rate = _shift_edge_param(
        preset["tts_rate"],
        user_rate_offset + tone_cfg.get("rate_delta", 0),
        "%",
        VOICE_TONE_LIMITS["rate_min"],
        VOICE_TONE_LIMITS["rate_max"],
    )
    pitch = _shift_edge_param(
        preset["tts_pitch"],
        user_pitch_offset + tone_cfg.get("pitch_delta", 0),
        "Hz",
        VOICE_TONE_LIMITS["pitch_min"],
        VOICE_TONE_LIMITS["pitch_max"],
    )
    volume = _shift_edge_param(
        preset.get("tts_volume", "+0%"),
        tone_cfg.get("volume_delta", 0),
        "%",
        VOICE_TONE_LIMITS["volume_min"],
        VOICE_TONE_LIMITS["volume_max"],
    )

    fx_cfg = dict(preset["fx"])
    for key, delta in (tone_cfg.get("fx_delta") or {}).items():
        if key not in fx_cfg:
            continue
        new_val = float(fx_cfg[key]) + float(delta)
        if key == "comp_ratio":
            new_val = max(1.0, min(6.0, new_val))
        elif key == "target_rms_db":
            new_val = max(-24.0, min(-10.0, new_val))
        fx_cfg[key] = new_val

    return preset["tts_voice"], rate, pitch, volume, fx_cfg


async def _stream_edge_tts(text: str, voice: str, rate: str, pitch: str, volume: str) -> bytes:
    communicate = edge_tts.Communicate(
        text=text,
        voice=voice,
        rate=rate,
        pitch=pitch,
        volume=volume,
    )
    audio_buffer = bytearray()
    async for chunk in communicate.stream():
        if chunk["type"] == "audio":
            audio_buffer.extend(chunk["data"])
    return bytes(audio_buffer)


async def generate_speech_bytes(
    text: str,
    lang_key: str,
    tone_key: str = "neutral",
) -> tuple[bytes | None, str]:
    speakable_text = clean_text_for_tts(text)
    if not speakable_text:
        return None, "audio/mp3"

    voice, rate, pitch, volume, fx_cfg = resolve_tts_settings(lang_key, tone_key)
    try:
        raw_audio = await asyncio.wait_for(
            _stream_edge_tts(speakable_text, voice, rate, pitch, volume),
            timeout=TTS_TIMEOUT_SECONDS,
        )
        if not raw_audio:
            return None, "audio/mp3"

        # voice_fx.py still returns (bytes, "audio/wav") or raw (bytes, "audio/mp3") fallback
        processed_bytes, mime_type = await voice_fx.process(raw_audio, fx_cfg)
        return processed_bytes or None, mime_type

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
        parsed.append({
            "id": make_msg_id(),
            "role": current_role,
            "text": text,
            "expression": expr,
            "tone": "neutral" if current_role == "model" else None,
        })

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

def _build_chat_response(meta: dict, audio_bytes: bytes | None):
    """Single-roundtrip frame: [4B big-endian JSON len][UTF-8 JSON][raw WAV/MP3]."""
    if not audio_bytes:
        return meta
    meta_bytes = json.dumps(meta, ensure_ascii=False).encode("utf-8")
    payload = struct.pack(">I", len(meta_bytes)) + meta_bytes + audio_bytes
    return Response(
        content=payload,
        media_type="application/octet-stream",
        headers={"Cache-Control": "no-store"},
    )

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
            journal_entries=journal_store.items,
        )
        llm_provider.sync_system_prompt(history_snapshot, char_prompt)

    try:
        reply_text, expr_name, tone_name = await llm_provider.generate(
            user_text, history_snapshot, openai_prompt
        )
        reply_text = reply_text.strip()
        if not reply_text:
            raise RuntimeError("LLM returned an empty reply.")

        user_msg_id = make_msg_id()
        reply_msg_id = make_msg_id()
        async with session_lock:
            if session_version == start_version:
                conversation_history.append({
                    "id": user_msg_id,
                    "role": "user",
                    "text": user_text,
                    "expression": None,
                    "tone": None,
                })
                conversation_history.append({
                    "id": reply_msg_id,
                    "role": "model",
                    "text": reply_text,
                    "expression": expr_name,
                    "tone": tone_name,
                })
            else:
                return {"stale": True}

        audio_bytes, audio_mime = await generate_speech_bytes(reply_text, active_lang, tone_name)
        async with session_lock:
            if session_version != start_version:
                return {"stale": True}

        meta = {
            "reply": reply_text,
            "expression": expr_name,
            "tone": tone_name,
            "user_msg_id": user_msg_id,
            "reply_msg_id": reply_msg_id,
            "audio_mime": audio_mime,
            "has_audio": bool(audio_bytes),
        }

        if not audio_bytes:
            return meta

        # Single-roundtrip frame: [4B big-endian JSON byte len][UTF-8 JSON][raw WAV/MP3]
        meta_bytes = json.dumps(meta, ensure_ascii=False).encode("utf-8")

        return _build_chat_response(meta, audio_bytes)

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

@app.delete("/api/chat/messages/{msg_id}")
async def delete_chat_message(msg_id: str):
    """Deletes one message from backend history and resyncs stateful Gemini sessions."""
    global conversation_history, session_version
    async with session_lock:
        idx = next((i for i, item in enumerate(conversation_history) if item.get("id") == msg_id), None)
        if idx is None:
            raise HTTPException(status_code=404, detail="Message not found.")
        session_version += 1
        conversation_history.pop(idx)
        llm_provider.reset(list(conversation_history))
        remaining = len(conversation_history)
    return {"status": "ok", "deleted_id": msg_id, "count": remaining}

@app.post("/api/chat/messages/{msg_id}/replay")
async def replay_chat_message(msg_id: str):
    """Re-synthesizes one saved AI bubble using its stored tone (0 LLM tokens, 0 disk cache)."""
    async with session_lock:
        target = next((m for m in conversation_history if m.get("id") == msg_id), None)
        if target is None:
            raise HTTPException(status_code=404, detail="Message not found.")
        if target.get("role") != "model":
            raise HTTPException(status_code=400, detail="Only assistant replies can be replayed.")
        text = str(target.get("text") or "").strip()
        tone_name = sanitize_tone(target.get("tone"))
        active_lang = active_tts_lang

    audio_bytes, audio_mime = await generate_speech_bytes(text, active_lang, tone_name)
    if not audio_bytes:
        return Response(status_code=204)
    return Response(
        content=audio_bytes,
        media_type=audio_mime,
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/chat/regenerate")
async def regenerate_last_reply():
    """Re-rolls the latest AI bubble while keeping the preceding user turn intact."""
    global session_version
    async with session_lock:
        if (
            len(conversation_history) < 2
            or conversation_history[-1].get("role") != "model"
            or conversation_history[-2].get("role") != "user"
        ):
            raise HTTPException(
                status_code=400,
                detail="Only the latest assistant reply with a preceding user message can be regenerated.",
            )
        start_version = session_version
        full_history_snapshot = list(conversation_history)
        history_before_pair = list(conversation_history[:-2])
        user_msg_id = conversation_history[-2].get("id")
        user_text = conversation_history[-2]["text"]
        active_lang = active_tts_lang
        char_prompt, openai_prompt = build_system_prompts(
            active_lang,
            memories=memory_store.items,
            time_info=get_time_context(),
            journal_entries=journal_store.items,
        )
        # Stateful Gemini needs its chat session rewound before re-sending user_text
        if isinstance(llm_provider, GeminiProvider):
            llm_provider.system_prompt = char_prompt
            llm_provider.reset(history_before_pair)
        else:
            llm_provider.sync_system_prompt(history_before_pair, char_prompt)

    try:
        reply_text, expr_name, tone_name = await llm_provider.generate(
            user_text, history_before_pair, openai_prompt
        )
        reply_text = reply_text.strip()
        if not reply_text:
            raise RuntimeError("LLM returned an empty reply.")

        new_reply_id = make_msg_id()
        async with session_lock:
            if session_version != start_version:
                return {"stale": True}
            session_version += 1
            regen_version = session_version
            conversation_history[-1] = {
                "id": new_reply_id,
                "role": "model",
                "text": reply_text,
                "expression": expr_name,
                "tone": tone_name,
            }

        audio_bytes, audio_mime = await generate_speech_bytes(reply_text, active_lang, tone_name)
        async with session_lock:
            if session_version != regen_version:
                return {"stale": True}

        meta = {
            "reply": reply_text,
            "expression": expr_name,
            "tone": tone_name,
            "user_msg_id": user_msg_id,
            "reply_msg_id": new_reply_id,
            "audio_mime": audio_mime,
            "has_audio": bool(audio_bytes),
        }
        return _build_chat_response(meta, audio_bytes)

    except Exception as exc:
        # Roll back stateful Gemini session so it matches the untouched conversation_history
        if isinstance(llm_provider, GeminiProvider):
            async with session_lock:
                if session_version == start_version:
                    llm_provider.reset(full_history_snapshot)
        print(f"[Regenerate Error | {ACTIVE_PROVIDER_KEY}] {exc}")
        raise HTTPException(status_code=500, detail=f"{ACTIVE_PROVIDER_KEY} regenerate error: {exc}")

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
            journal_entries=journal_store.items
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

class JournalCreateRequest(BaseModel):
    title: str = ""
    summary: str
    pinned: bool = False


class JournalUpdateRequest(BaseModel):
    title: str | None = None
    summary: str | None = None
    pinned: bool | None = None


def _parse_recap_output(raw_text: str) -> tuple[str, str]:
    cleaned = THINK_TAG_RE.sub("", raw_text or "").strip()
    cleaned = CODE_FENCE_RE.sub("", cleaned).strip()
    fallback_title = datetime.now().strftime("%b %d Session")

    for candidate in (cleaned, (JSON_OBJECT_RE.search(cleaned).group(0) if JSON_OBJECT_RE.search(cleaned) else "")):
        if not candidate:
            continue
        try:
            data = json.loads(candidate)
            if isinstance(data, dict) and isinstance(data.get("summary"), str):
                title = str(data.get("title") or fallback_title).strip() or fallback_title
                summary = data["summary"].strip()
                if summary:
                    return title[:MAX_JOURNAL_TITLE_LENGTH], summary[:MAX_JOURNAL_SUMMARY_LENGTH]
        except (json.JSONDecodeError, TypeError):
            pass

    return fallback_title, " ".join(cleaned.split())[:MAX_JOURNAL_SUMMARY_LENGTH]


@app.get("/api/journal")
async def list_journal():
    async with session_lock:
        entries = journal_store.get_sorted()
    return {
        "entries": entries,
        "max_items": MAX_JOURNAL_ENTRIES,
        "max_title_length": MAX_JOURNAL_TITLE_LENGTH,
        "max_summary_length": MAX_JOURNAL_SUMMARY_LENGTH,
        "max_prompt_items": MAX_JOURNAL_PROMPT_ENTRIES,
    }


@app.post("/api/journal")
async def create_journal_entry(request: JournalCreateRequest):
    try:
        async with session_lock:
            entry, entries = journal_store.add(request.title, request.summary, pinned=request.pinned)
        return {"status": "ok", "entry": entry, "entries": entries}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/journal/recap")
async def recap_current_chat():
    """Summarizes the current chat session into one compact diary slot."""
    async with session_lock:
        snapshot = list(conversation_history[-24:])
        if len(journal_store.items) >= MAX_JOURNAL_ENTRIES:
            raise HTTPException(
                status_code=400,
                detail=f"Diary is full ({MAX_JOURNAL_ENTRIES} max). Delete an old entry first.",
            )

    if not snapshot:
        raise HTTPException(
            status_code=400,
            detail="Chat history is empty—talk a bit before saving a recap.",
        )

    # Cap each line so a pasted wall of text doesn't burn free daily Neurons
    transcript_lines = []
    for item in snapshot:
        speaker = "User" if item["role"] == "user" else CHARACTER_NAME
        snippet = " ".join(str(item.get("text", "")).split())[:320]
        if snippet:
            transcript_lines.append(f"{speaker}: {snippet}")

    recap_system = (
        "Summarize this conversation into a short third-person diary recap for future context. "
        "Capture the main topics, emotional tone, and any events/plans mentioned in 2 to 3 concise sentences "
        f"(under {MAX_JOURNAL_SUMMARY_LENGTH} characters). "
        'Respond ONLY with valid JSON: {"title": "2 to 5 word title", "summary": "2 to 3 sentence recap."}'
    )
    try:
        raw = await llm_provider.generate_raw(recap_system, "\n".join(transcript_lines), max_tokens=300)
        title, summary = _parse_recap_output(raw)
        if not summary:
            raise RuntimeError("LLM returned an empty recap.")
        async with session_lock:
            entry, entries = journal_store.add(title, summary, pinned=False)
        return {"status": "ok", "entry": entry, "entries": entries}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        print(f"[Journal Recap Error] {exc}")
        raise HTTPException(status_code=500, detail=f"Recap failed: {exc}")


@app.patch("/api/journal/{entry_id}")
async def update_journal_entry(entry_id: str, request: JournalUpdateRequest):
    try:
        async with session_lock:
            result = journal_store.update(
                entry_id,
                title=request.title,
                summary=request.summary,
                pinned=request.pinned,
            )
        if result is None:
            raise HTTPException(status_code=404, detail="Diary entry not found.")
        entry, entries = result
        return {"status": "ok", "entry": entry, "entries": entries}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.delete("/api/journal/{entry_id}")
async def delete_journal_entry(entry_id: str):
    async with session_lock:
        entries = journal_store.delete(entry_id)
    if entries is None:
        raise HTTPException(status_code=404, detail="Diary entry not found.")
    return {"status": "ok", "entries": entries}

class SettingsUpdateRequest(BaseModel):
    rate_offset: int | None = None
    pitch_offset: int | None = None
    vad_min_silence: float | None = None
    temperature: float | None = None
    max_history_messages: int | None = None
    debug_llm_logs: bool | None = None

class SttToggleRequest(BaseModel):
    enabled: bool


@app.get("/api/stt")
async def get_stt_status():
    return {
        "enabled": bool(settings_store.get("stt_enabled")),
        "loaded": stt_engine is not None,
        "switching": stt_is_switching,
    }


@app.post("/api/stt")
async def toggle_stt(request: SttToggleRequest):
    """Turns SenseVoiceSmall ON or OFF safely and saves your choice."""
    target = bool(request.enabled)
    async with stt_toggle_lock:
        if target:
            # Load first so user_settings.json stays False if loading fails
            try:
                await load_stt_engine()
            except Exception as exc:
                print(f"[STT Error] Could not load model: {exc}")
                raise HTTPException(status_code=500, detail=f"Failed to load STT model: {exc}")
            async with session_lock:
                settings_store.update({"stt_enabled": True})
        else:
            # Flip setting off first so new /ws/stt connections reject right away
            async with session_lock:
                settings_store.update({"stt_enabled": False})
            await unload_stt_engine()

        return {
            "status": "ok",
            "enabled": bool(settings_store.get("stt_enabled")),
            "loaded": stt_engine is not None,
        }

@app.get("/api/settings")
async def get_settings():
    async with session_lock:
        active_lang = active_tts_lang
        values = settings_store.get_effective()
    preset = TTS_PRESETS[active_lang]
    return {
        "values": values,
        "defaults": settings_store.defaults,
        "specs": SETTING_SPECS,
        "provider": ACTIVE_PROVIDER_KEY,
        "active_language": active_lang,
        "base_rate": preset["tts_rate"],
        "base_pitch": preset["tts_pitch"],
    }


@app.patch("/api/settings")
async def update_settings(request: SettingsUpdateRequest):
    patch = request.model_dump(exclude_none=True)
    try:
        async with session_lock:
            values = settings_store.update(patch)
            llm_provider.apply_runtime_settings(
                values["temperature"],
                values["max_history_messages"],
            )
        return {"status": "ok", "values": values}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/settings/reset")
async def reset_settings():
    async with session_lock:
        # Keep the user's current STT ON/OFF choice intact when resetting sliders
        keep_stt = bool(settings_store.get("stt_enabled"))
        values = settings_store.reset()
        if values.get("stt_enabled") != keep_stt:
            values = settings_store.update({"stt_enabled": keep_stt})
        llm_provider.apply_runtime_settings(
            values["temperature"],
            values["max_history_messages"],
        )
    return {"status": "ok", "values": values}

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
    async with stt_lock:
        if stt_engine is None or not settings_store.get("stt_enabled"):
            await websocket.send_json({"type": "error", "message": "STT is turned off."})
            await websocket.close(code=1000, reason="STT disabled")
            return
        vad = stt_engine.create_vad(min_silence_duration=settings_store.get("vad_min_silence"))
        active_stt_sockets.add(websocket)

    async def process_vad_segments() -> None:
        while not vad.empty():
            segment = vad.front
            samples = list(segment.samples)
            vad.pop()
            transcript = await transcribe_with_lock(stt_engine.transcribe_samples, samples)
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
    finally:
        active_stt_sockets.discard(websocket)


app.mount("/static", StaticFiles(directory="static"), name="static")


@app.get("/")
def serve_home():
    return FileResponse("static/index.html")