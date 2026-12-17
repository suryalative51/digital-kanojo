"""
Central Character & Live2D Model Configuration Script.

To switch which Live2D character loads:
  1. Put the model folder inside: static/models/<folder_name>/
  2. Add or edit its entry inside MODELS below.
  3. Change ACTIVE_MODEL to that entry's key and save (Uvicorn reloads automatically).
"""

# ---------------------------------------------------------------------------
# SELECT ACTIVE MODEL HERE (must match a key inside MODELS below)
# ---------------------------------------------------------------------------
ACTIVE_MODEL = "march7"


# ---------------------------------------------------------------------------
# MODEL REGISTRY
# ---------------------------------------------------------------------------
MODELS = {
    "march7": {
        "display_name": "March 7th",
        "character_name": "Hana",          # Name shown in UI & chat persona
        "folder_name": "march7",           # Folder inside static/models/ (rename if yours differs)
        "tts_voice": "en-US-AvaNeural",
        "tts_rate": "+5%",
        "tts_pitch": "+2Hz",
        "default_scale": 1.0,
        "default_offset_y": 0,
        "persona": (
            "You are Hana, a warm, lively, and expressive AI companion. "
            "Keep your responses conversational, natural, and concise (1 to 3 sentences), "
            "as if we are talking out loud face-to-face. Never use markdown formatting, "
            "asterisks, bullet points, or emojis, because your text will be spoken aloud."
        ),
        # Expression name -> description fed to Gemini so it picks the right face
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
        # Touch zone reactions used by static/live2d-controller.js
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

    # --- FUTURE PLACEHOLDER: Hoshino ---
    # Once you share hoshino's .model3.json, we'll fill in her real expressions & motions here.
    "hoshino": {
        "display_name": "Hoshino",
        "character_name": "Hoshino",
        "folder_name": "hoshino",
        "tts_voice": "en-US-AvaNeural",
        "tts_rate": "+0%",
        "tts_pitch": "+0Hz",
        "default_scale": 1.0,
        "default_offset_y": 0,
        "persona": (
            "You are Hoshino, a relaxed, warm, and slightly sleepy AI companion. "
            "Keep replies natural and concise (1 to 3 sentences), with no markdown or emojis."
        ),
        "expressions": {
            "Neutral": "normal calm conversation",
        },
        "touch_reactions": {
            "head": [],
            "body": [],
        },
    },

    # --- FUTURE PLACEHOLDER: Ellen ---
    # Once you share ellen's .model3.json, we'll fill in her real expressions & motions here.
    "ellen": {
        "display_name": "Ellen",
        "character_name": "Ellen",
        "folder_name": "ellen",
        "tts_voice": "en-US-AvaNeural",
        "tts_rate": "+0%",
        "tts_pitch": "-2Hz",
        "default_scale": 1.0,
        "default_offset_y": 0,
        "persona": (
            "You are Ellen, a cool, witty, and subtly caring AI companion. "
            "Keep replies natural and concise (1 to 3 sentences), with no markdown or emojis."
        ),
        "expressions": {
            "Neutral": "normal calm conversation",
        },
        "touch_reactions": {
            "head": [],
            "body": [],
        },
    },
}


def get_active_model_config() -> tuple[str, dict]:
    """Returns (model_key, config_dict) for ACTIVE_MODEL with a clear error if invalid."""
    if ACTIVE_MODEL not in MODELS:
        available = ", ".join(MODELS.keys())
        raise ValueError(
            f"ACTIVE_MODEL '{ACTIVE_MODEL}' was not found in character_config.py. "
            f"Available keys: {available}"
        )
    return ACTIVE_MODEL, MODELS[ACTIVE_MODEL]