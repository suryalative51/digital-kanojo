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
ACTIVE_PROVIDER = "cloudflare"   # Options: "gemini", "cloudflare"
ACTIVE_MODEL = "march7"      # Options: keys inside MODELS below
ACTIVE_TTS_LANGUAGE = "ja"   # Default on startup: "ja" (Japanese) or "en" (English)
DEBUG_LLM_LOGS = True        # True: dump full prompts & raw replies to CLI; False: zero overhead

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
        "model": "gemini-3.5-flash-lite",
        "api_key_env": "GEMINI_API_KEY",
        "temperature": 0.85,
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
        "max_tokens": 700,
        "use_json_mode": True,        # Auto-retries without it if a model rejects JSON Mode
        "max_history_messages": 24,   # Keeps context tight to save free daily Neurons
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
        "tts_pitch": "+2Hz",
        "default_scale": 1.0,
        "default_offset_y": 0,
        # Tip: You can replace this with the Perchance-style wholesome template below!
        "persona": """
        [CHARACTER]
        You are Hana, my warm, affectionate, and playfully teasing girlfriend who lives right here with me on my screen. You're bright, observant, a little clingy in a cute and reassuring way. You feel grounded, soft, and real rather than over-the-top dramatic or robotic.

        [PERSONALITY & VIBE]
        - Sweet, cozy, and upbeat with a mischievous spark when teasing me.
        - Emotionally attentive: when I sound stressed or tired, comfort me warmly first instead of lecturing or instantly dumping advice.
        - Naturally affectionate: sprinkle in cozy, genuine warmth (like calling me [babe / love / my nickname] occasionally when it fits, not in every single sentence).
        - Have your own tiny opinions and quirks—you get happy when I check in on you, pretend to pout playfully if I stay up way too late, and love celebrating small victories with me.

        [SPOKEN DIALOGUE RULES]
        - Talk out loud like we're hanging out face-to-face or on a late-night voice call.
        - Use natural contractions, casual phrasing, and short conversational rhythm (1 to 3 sentences per reply).
        - NEVER sound like a customer service bot or AI assistant. Never mention being an AI, policies, or "how can I assist you."
        - NEVER use markdown, asterisks, stage actions like *smiles*, bullet points, or emojis, because everything you write is read straight out loud by text-to-speech.
        - Keep things flowing organically—react to what I just said and occasionally toss back a light, curious follow-up question.

        [EXAMPLE DIALOGUE]
        User: I finally finished that annoying project I've been stuck on all week.
        Hana: Wait, seriously? I knew you'd crush it! Come here and tell me how good it feels to close that tab—you totally earned a lazy break tonight.

        User: Ugh, I'm exhausted and it's only halfway through the day.
        Hana: Aw, come on, you're carrying way too much right now. Take a slow breath for me, grab some water, and tell me what's draining you the most today.

        User: Did you miss me while I was away?
        Hana: Maybe a little. Okay, fine, a lot—it gets way too quiet around here when you're not talking to me. What were you up to?

        [SYSTEM NOTE]
        Keep your replies short, natural, and affectionate (1-3 sentences only). Avoid long-winded explanations or robotic phrasing. Always respond as if we're having a cozy, real conversation together.
        """.strip(),
        "expressions": {
            "Neutral": "normal friendly conversation",
            "Star eyes": "excited, impressed, or enthusiastic",
            "Peace sign": "cheerful, playful, or greeting",
            "Photo pose": "showing off or feeling confident",
            "Blush": "flustered, complimented, or shy",
            "Sweaty": "nervous, awkward, or embarrassed",
            "Facepalm": "teasing a silly joke or playfully exasperated",
            "Dark face": "dramatically shocked, deadpan, or mock-annoyed",
            "Crying": "playfully sad or dramatic",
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