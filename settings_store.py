"""
Minimal runtime settings override store backed by user_settings.json.
Only keys that differ from defaults are written to disk, so editing defaults
in character_config.py keeps working cleanly without stale JSON overrides.
"""

from datetime import datetime
import json
import os
from pathlib import Path
from typing import Any

# Hard safety bounds enforced server-side before saving or applying
SETTING_SPECS: dict[str, dict[str, Any]] = {
    "rate_offset": {"type": "int", "min": -20, "max": 20, "step": 1},
    "pitch_offset": {"type": "int", "min": -15, "max": 15, "step": 1},
    "vad_min_silence": {"type": "float", "min": 0.35, "max": 1.50, "step": 0.05},
    "temperature": {"type": "float", "min": 0.0, "max": 1.50, "step": 0.05},
    "max_history_messages": {"type": "int", "min": 4, "max": 40, "step": 2},
    "debug_llm_logs": {"type": "bool"},
    "stt_enabled": {"type": "bool"},
}


def _coerce_value(key: str, raw: Any) -> Any:
    spec = SETTING_SPECS[key]
    kind = spec["type"]

    if kind == "bool":
        if not isinstance(raw, bool):
            raise ValueError(f"'{key}' must be a boolean.")
        return raw

    # Reject booleans explicitly because isinstance(True, int) is True in Python
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError(f"'{key}' must be a number.")

    low, high = spec["min"], spec["max"]
    if kind == "int":
        return max(int(low), min(int(high), int(round(raw))))
    return round(max(float(low), min(float(high), float(raw))), 2)


class SettingsStore:
    def __init__(self, path: str | Path, defaults: dict[str, Any]):
        self.path = Path(path)
        self.defaults = {k: _coerce_value(k, defaults[k]) for k in SETTING_SPECS}
        self.overrides: dict[str, Any] = self._load()

    def _backup_corrupt_file(self) -> None:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        backup_path = self.path.with_name(f"{self.path.stem}.corrupt.{stamp}{self.path.suffix}")
        try:
            self.path.replace(backup_path)
            print(f"[Settings Warning] Backed up corrupt file to '{backup_path}'.")
        except OSError as exc:
            print(f"[Settings Warning] Could not back up '{self.path}' ({exc}).")

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {}
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                print(f"[Settings Warning] '{self.path}' is not a JSON object; using defaults.")
                self._backup_corrupt_file()
                return {}

            loaded: dict[str, Any] = {}
            for key, raw in data.items():
                if key not in SETTING_SPECS:
                    continue
                try:
                    val = _coerce_value(key, raw)
                except ValueError:
                    continue
                if val != self.defaults[key]:
                    loaded[key] = val
            return loaded
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            print(f"[Settings Warning] Corrupt '{self.path}' ({exc}); using defaults.")
            self._backup_corrupt_file()
            return {}
        except Exception as exc:
            print(f"[Settings Warning] Could not load '{self.path}' ({exc}); using defaults.")
            return {}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.path.with_suffix(self.path.suffix + ".tmp")
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(self.overrides, f, indent=2, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, self.path)
        except Exception:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            raise

    def get(self, key: str) -> Any:
        # Fast in-memory lookup (zero disk I/O per chat turn)
        return self.overrides.get(key, self.defaults[key])

    def get_effective(self) -> dict[str, Any]:
        merged = dict(self.defaults)
        merged.update(self.overrides)
        return merged

    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(patch, dict):
            raise ValueError("Settings payload must be an object.")

        next_overrides = dict(self.overrides)
        changed = False
        for key, raw in patch.items():
            if raw is None or key not in SETTING_SPECS:
                continue
            val = _coerce_value(key, raw)
            if val == self.defaults[key]:
                if key in next_overrides:
                    del next_overrides[key]
                    changed = True
            elif next_overrides.get(key) != val:
                next_overrides[key] = val
                changed = True

        if changed:
            prev = self.overrides
            self.overrides = next_overrides
            try:
                self._save()
            except Exception:
                self.overrides = prev
                raise
        return self.get_effective()

    def reset(self) -> dict[str, Any]:
        if self.overrides:
            prev = self.overrides
            self.overrides = {}
            try:
                self._save()
            except Exception:
                self.overrides = prev
                raise
        return self.get_effective()