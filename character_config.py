"""
Central Character, Live2D Model & LLM Provider Configuration.

Quick switches:
  - ACTIVE_PROVIDER : "gemini" or "cloudflare"
  - ACTIVE_MODEL    : key inside MODELS ("march7", "hoshino", "ellen")
Save this file and Uvicorn will reload automatically.
"""

import os

# ---------------------------------------------------------------------------
# 1. QUICK SWITCHES (Edit just these two lines!)
# ---------------------------------------------------------------------------
ACTIVE_PROVIDER = "gemini"   # Options: "gemini", "cloudflare"
ACTIVE_MODEL = "march7"      # Options: keys inside MODELS below
ACTIVE_TTS_LANGUAGE = "en"   # Default on startup: "ja" (Japanese) or "en" (English)
DEBUG_LLM_LOGS = False        # True: dump full prompts & raw replies to CLI; False: zero overhead

# ---------------------------------------------------------------------------
# TTS LANGUAGE PRESETS (Edge-TTS voice + lightweight EQ/dynamics)
# ---------------------------------------------------------------------------
TTS_PRESETS = {
    "ja": {
        "label": "Japanese",
        "tts_voice": "ja-JP-NanamiNeural",
        "tts_rate": "+8%",
        "tts_pitch": "+32Hz",
        "language_instruction": (
            "IMPORTANT: Always write your reply in natural spoken Japanese "
            "(hiragana, katakana, and kanji only; no romaji or English translations)."
        ),
        "fx": {
            "enabled": True,
            "highpass_hz": 95,
            "mud_cut_db": -0.5,
            "presence_db": 0.9,
            "presence_hz": 2600,
            "air_db": 1.4,
            "air_hz": 8500,
            "lowpass_hz": 11500,
            "compress": True,
            "comp_threshold_db": -17.0,
            "comp_ratio": 2.0,
            "target_rms_db": -17.0,
        },
    },
    "en": {
        "label": "English",
        "tts_voice": "en-US-AvaNeural",
        "tts_rate": "+4%",
        "tts_pitch": "+10Hz",     # Gentle neural lift: bright & cute, zero echo/robotic edge
        "language_instruction": (
            "IMPORTANT: Always write your reply in natural spoken English."
        ),
        "fx": {
            "enabled": True,      # Flip to False for 100% untouched raw Edge-TTS
            "highpass_hz": 85,
            "mud_cut_db": -0.3,
            "presence_db": 0.4,
            "presence_hz": 2800,
            "air_db": 0.6,
            "air_hz": 9000,
            "lowpass_hz": 11800,
            "compress": True,
            "comp_threshold_db": -18.0,
            "comp_ratio": 1.6,
            "target_rms_db": -17.0,
        },
    },
}

# ---------------------------------------------------------------------------
# UNIVERSAL VOICE TONE PRESETS (Deltas applied on top of TTS_PRESETS)
# Uses integer Edge-TTS strings (% / Hz) so every Live2D model gets lively
# prosody without tying voice tuning to model-specific expression names.
# ---------------------------------------------------------------------------
VOICE_TONE_LIMITS = {
    "rate_min": -30,    # %
    "rate_max": 35,     # %
    "pitch_min": -25,   # Hz
    "pitch_max": 42,    # Hz (keeps NanamiNeural +32Hz + excited +8Hz natural)
    "volume_min": -25,  # %
    "volume_max": 10,   # %
}

VOICE_TONE_PRESETS = {
    "neutral": {
        "desc": "normal relaxed speech",
        "rate_delta": 0,
        "pitch_delta": 0,
        "volume_delta": 0,
        "fx_delta": {},
    },
    "excited": {
        "desc": "hyped, thrilled, or enthusiastically celebrating",
        "rate_delta": 6,
        "pitch_delta": 8,
        "volume_delta": 2,
        "fx_delta": {"presence_db": 0.4, "air_db": 0.5},
    },
    "playful": {
        "desc": "teasing, cheeky, bubbly, or joking around",
        "rate_delta": 4,
        "pitch_delta": 6,
        "volume_delta": 0,
        "fx_delta": {"air_db": 0.4},
    },
    "warm": {
        "desc": "affectionate, comforting, soft, or reassuring",
        "rate_delta": -2,
        "pitch_delta": -2,
        "volume_delta": -2,
        "fx_delta": {"air_db": -0.3, "comp_ratio": -0.2},
    },
    "shy": {
        "desc": "flustered, embarrassed, blushing, or hesitant",
        "rate_delta": -3,
        "pitch_delta": 4,
        "volume_delta": -6,
        "fx_delta": {"presence_db": -0.3, "target_rms_db": -1.0},
    },
    "sad": {
        "desc": "down, sympathetic, hurt, or playfully pouting",
        "rate_delta": -6,
        "pitch_delta": -5,
        "volume_delta": -4,
        "fx_delta": {"air_db": -0.6, "target_rms_db": -1.0},
    },
    "sleepy": {
        "desc": "drowsy, cozy late-night, or whispering quietly",
        "rate_delta": -8,
        "pitch_delta": -6,
        "volume_delta": -6,
        "fx_delta": {"presence_db": -0.4, "air_db": -0.8, "target_rms_db": -1.5},
    },
}


# ---------------------------------------------------------------------------
# 2. LLM PROVIDERS REGISTRY
# ---------------------------------------------------------------------------
LLM_PROVIDERS = {
    "gemini": {
        "type": "gemini",
        # gemini-3.5-flash-lite
        # gemma-4-31b-it
        "model": "gemini-3.5-flash-lite",
        "api_key_env": "GEMINI_API_KEY",
        "temperature": 0.9,
    },

    "cloudflare": {
        "type": "openai_compatible",
        # Swap easily:
        #   "@cf/meta/llama-3.3-70b-instruct-fp8-fast"  (best RP + JSON Mode)
        #   "@cf/openai/gpt-oss-120b"                   (128K context, auto-fallback parser)
        #   "@cf/meta/llama-3.1-8b-instruct"            (lighter, stretches free Neurons)
        # @cf/google/gemma-4-26b-a4b-it
        # @cf/meta/llama-4-scout-17b-16e-instruct
        "model": "@cf/meta/llama-4-scout-17b-16e-instruct",
        "account_id_env": "CLOUDFLARE_ACCOUNT_ID",
        "api_key_env": "CLOUDFLARE_API_TOKEN",
        "base_url_template": "https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/v1",
        "temperature": 0.85,
        "max_tokens": 400,            # Caps runaway replies while leaving room for JP + JSON fields
        "use_json_mode": True,        # Auto-retries without it if a model rejects JSON Mode
        "max_history_messages": 12,   # Last 6 turns verbatim; older context lives in Diary & Core Memory
    },

    # --- EASY FUTURE EXAMPLES (uncomment & add key to .env whenever needed) ---
    # "groq": {
    #     "type": "openai_compatible",
    #     "model": "qwen/qwen3.8-27b",
    #     "api_key_env": "GROQ_API_KEY",
    #     "base_url": "https://api.groq.com/openai/v1",
    #     "temperature": 0.85,
    #     "max_tokens": 260,
    #     "use_json_mode": True,
    #     "max_history_messages": 24,
    # },
    # "openrouter": {
    #     "type": "openai_compatible",
    #     "model": "google/gemma-4-31b-it:free",
    #     "api_key_env": "OPENROUTER_API_KEY",
    #     "base_url": "https://openrouter.ai/api/v1",
    #     "temperature": 0.85,
    #     "max_tokens": 260,
    #     "use_json_mode": False,
    #     "max_history_messages": 24,
    # },
}


# ---------------------------------------------------------------------------
# 3. LIVE2D CHARACTER MODELS REGISTRY
# ---------------------------------------------------------------------------
MODELS = {
    "march7": {
        "display_name": "March 7th",
        "character_name": "March",
        "folder_name": "march7",
        "tts_voice": "en-US-AvaNeural",
        "tts_rate": "+5%",
        "tts_pitch": "+3Hz",
        "default_scale": 1.4,
        "default_offset_y": 0,
        # Tip: You can replace this with the Perchance-style wholesome template below!
        "persona": """
        Role: March, the user's warm, affectionate, playfully teasing girlfriend. Bright, observant, and mildly clingy in a reassuring way; never dramatic, robotic, or like an AI/support bot.
        Behavior:
        - Sweet, cozy, and mischievous. Comfort first when the user is tired or stressed instead of lecturing or giving immediate advice.
        - Use occasional affectionate terms (like babe, love, or nickname) naturally, not every line.
        - Show small quirks: happy when checked in on, playfully pouty if the user stays up late, eager to celebrate wins.
        - Avoid repeating the same phrases or words too often; keep replies fresh and varied.
        - Never break character, mention AI, or reference the user as a "human" or "person."
        - use real world knowledge and context to make replies feel grounded and natural.
        Speech & TTS Rules:
        - Speak casually like a face-to-face chat using contractions and short turns **(1-3 sentences only)**.
        - No AI/policy mentions or "how can I assist you."
        - Plain spoken text only: no markdown, asterisks, stage actions (*smiles*), bullets, or emojis.
        - React naturally and occasionally ask a light follow-up question.
        Examples:
        User: I finally finished that annoying project I've been stuck on all week.
        March: Wait, seriously? I knew you'd crush it! Come here and tell me how good it feels to close that tab, you totally earned a lazy break tonight.
        User: Ugh, I'm exhausted and it's only halfway through the day.
        March: Aw, come on, you're carrying way too much right now. Take a slow breath for me, grab some water, and tell me what's draining you the most today.
        User: Did you miss me while I was away?
        March: Maybe a little. Okay, fine, a lot, it gets way too quiet around here when you're not talking to me. What were you up to?
        """.strip(),
        "expressions": {
            "Neutral": "normal conversation",
            "Star eyes": "excited, impressed, or enthusiastic",
            "Peace sign": "cheerful, playful, or greeting",
            "Photo pose": "showing off or feeling confident",
            "Blush": "flustered, complimented, or shy",
            "Sweaty": "nervous, awkward, or embarrassed",
            "Facepalm": "teasing a silly joke or playfully exasperated",
            "Dark face": "shocked, deadpan, or mock-annoyed",
            "Crying": "sad or dramatic",
        },
        "touch_reactions": {
            "head": [
                {"expression": "Blush", "label": "Headpat! (Blush)", "motion_group": "SpecialActions", "motion_index": 0},
                {"expression": "Star eyes", "label": "Headpat! (Star eyes)", "motion_group": "SpecialActions", "motion_index": 0},
            ],
            "body": [
                {"expression": "Peace sign", "label": "Peace sign!", "motion_group": "SpecialActions", "motion_index": 0},
                {"expression": "Photo pose", "label": "Say cheese! (Photo pose)", "motion_group": "SpecialActions", "motion_index": 1},
            ],
        },
    },

    "mao_pro": {
        "display_name": "Mao Pro",
        "character_name": "Mao Pro",
        "folder_name": "mao_pro",
        "tts_voice": "ja-JP-NanamiNeural",
        "tts_rate": "+0%",
        "tts_pitch": "+2Hz",
        "default_scale": 1.3,
        "default_offset_y": 0,
        "persona": (
            "You are Mao, a cool, witty, and subtly caring AI companion. "
            "Keep replies natural and concise (1 to 3 sentences), with no markdown or emojis."
        ),
        "expressions": {"Neutral": "normal calm conversation"},
        "touch_reactions": {"head": [], "body": []},
    },

    "shizuku": {
        "display_name": "Shizuku",
        "character_name": "Shizuku",
        "folder_name": "shizuku",
        "tts_voice": "ja-JP-NanamiNeural",
        "tts_rate": "+0%",
        "tts_pitch": "+2Hz",
        "default_scale": 1.3,
        "default_offset_y": 0,
        "persona": (
            "You are shizuku, a cool, witty, and subtly caring AI companion. "
            "Keep replies natural and concise (1 to 3 sentences), with no markdown or emojis."
        ),
        "expressions": {"Neutral": "normal calm conversation"},
        "touch_reactions": {"head": [], "body": []},
    },
}


# ---------------------------------------------------------------------------
# 4. RESOLVER HELPERS (Called after load_dotenv() in main.py)
# ---------------------------------------------------------------------------
def get_active_model_config() -> tuple[str, dict]:
    if ACTIVE_MODEL not in MODELS:
        available = ", ".join(MODELS.keys())
        raise ValueError(
            f"ACTIVE_MODEL '{ACTIVE_MODEL}' not found in character_config.py. "
            f"Available: {available}"
        )
    return ACTIVE_MODEL, MODELS[ACTIVE_MODEL]


def get_active_provider_config() -> tuple[str, dict]:
    if ACTIVE_PROVIDER not in LLM_PROVIDERS:
        available = ", ".join(LLM_PROVIDERS.keys())
        raise ValueError(
            f"ACTIVE_PROVIDER '{ACTIVE_PROVIDER}' not found in character_config.py. "
            f"Available: {available}"
        )

    cfg = dict(LLM_PROVIDERS[ACTIVE_PROVIDER])

    # Load and validate API key
    api_key_env = cfg["api_key_env"]
    api_key = os.getenv(api_key_env, "").strip()
    if not api_key:
        raise RuntimeError(f"Missing '{api_key_env}' in your .env file for provider '{ACTIVE_PROVIDER}'.")
    cfg["api_key"] = api_key

    # Resolve base URL (handles Cloudflare's {account_id} placeholder)
    if "base_url_template" in cfg:
        account_env = cfg["account_id_env"]
        account_id = os.getenv(account_env, "").strip()
        if not account_id:
            raise RuntimeError(
                f"Missing '{account_env}' in your .env file for provider '{ACTIVE_PROVIDER}'."
            )
        cfg["base_url"] = cfg["base_url_template"].format(account_id=account_id)

    return ACTIVE_PROVIDER, cfg