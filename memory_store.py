"""
Minimal Core Memory Notebook backed by a human-readable memory.json file.
Uses atomic writes (write tmp -> fsync -> os.replace) so Ctrl+C never corrupts data.
"""

from datetime import datetime
import json
import os
from pathlib import Path
import uuid

MAX_MEMORIES = 30         # Total saved entries allowed in memory.json
MAX_MEMORY_LENGTH = 160   # Keeps each note concise & token-friendly
MAX_PROMPT_MEMORIES = 20  # Top entries injected into system prompt (pinned first, then newest)


def _clean_text(raw: str) -> str:
    """Collapses newlines/tabs so a memory item cannot break prompt formatting."""
    return " ".join(str(raw or "").strip().split())


class MemoryStore:
    def __init__(self, path: str | Path = "memory.json"):
        self.path = Path(path)
        self.items: list[dict] = self._load()

    def _backup_corrupt_file(self) -> None:
        """Renames a broken memory.json aside once so future saves never erase it."""
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        backup_path = self.path.with_name(f"{self.path.stem}.corrupt.{stamp}{self.path.suffix}")
        try:
            self.path.replace(backup_path)
            print(f"[Memory Warning] Backed up corrupt file to '{backup_path}'.")
        except OSError as exc:
            print(f"[Memory Warning] Could not back up corrupt file '{self.path}' ({exc}).")
    
    def _load(self) -> list[dict]:
        if not self.path.exists():
            return []

        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, list):
                print(f"[Memory Warning] '{self.path}' is not a JSON list; starting empty.")
                self._backup_corrupt_file()
                return []

            cleaned: list[dict] = []
            seen_ids: set[str] = set()
            for entry in data:
                if not isinstance(entry, dict):
                    continue
                text = _clean_text(entry.get("text", ""))[:MAX_MEMORY_LENGTH]
                if not text:
                    continue

                item_id = str(entry.get("id", "")).strip() or uuid.uuid4().hex[:8]
                while item_id in seen_ids:
                    item_id = uuid.uuid4().hex[:8]
                seen_ids.add(item_id)

                cleaned.append({
                    "id": item_id,
                    "text": text,
                    "pinned": entry.get("pinned") is True,
                    "created_at": str(entry.get("created_at") or datetime.now().isoformat(timespec="seconds")),
                })
            cleaned.sort(
                key=lambda item: (item["pinned"], item["created_at"]),
                reverse=True,
            )
            return cleaned[:MAX_MEMORIES]

        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            print(f"[Memory Warning] Corrupt '{self.path}' ({exc}); starting empty.")
            self._backup_corrupt_file()
            return []
        except Exception as exc:
            # Leave file untouched on transient OS/permission errors
            print(f"[Memory Warning] Could not load '{self.path}' ({exc}); starting empty.")
            return []

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.path.with_suffix(self.path.suffix + ".tmp")
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(self.items, f, indent=2, ensure_ascii=False)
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

    def get_sorted(self) -> list[dict]:
        """Pinned items first, then newest first."""
        return sorted(
            self.items,
            key=lambda m: (1 if m.get("pinned") else 0, m.get("created_at", "")),
            reverse=True,
        )

    def add(self, text: str, pinned: bool = False) -> tuple[dict, list[dict]]:
        cleaned = _clean_text(text)
        if not cleaned:
            raise ValueError("Memory cannot be empty.")
        if len(cleaned) > MAX_MEMORY_LENGTH:
            raise ValueError(f"Keep memories under {MAX_MEMORY_LENGTH} characters.")
        if len(self.items) >= MAX_MEMORIES:
            raise ValueError(f"Notebook is full ({MAX_MEMORIES} max). Delete one first.")

        existing_ids = {item["id"] for item in self.items}
        new_id = uuid.uuid4().hex[:8]
        while new_id in existing_ids:
            new_id = uuid.uuid4().hex[:8]

        entry = {
            "id": new_id,
            "text": cleaned,
            "pinned": bool(pinned),
            "created_at": datetime.now().isoformat(timespec="seconds"),
        }
        self.items.append(entry)
        try:
            self._save()
        except Exception:
            self.items.pop()
            raise
        return entry, self.get_sorted()

    def update(self, memory_id: str, text: str | None = None, pinned: bool | None = None) -> tuple[dict, list[dict]] | None:
        target = next((item for item in self.items if item["id"] == memory_id), None)
        if target is None:
            return None

        changed = False
        previous_text = target["text"]
        previous_pinned = target["pinned"]
        if text is not None:
            cleaned = _clean_text(text)
            if not cleaned:
                raise ValueError("Memory cannot be empty.")
            if len(cleaned) > MAX_MEMORY_LENGTH:
                raise ValueError(f"Keep memories under {MAX_MEMORY_LENGTH} characters.")
            if target["text"] != cleaned:
                target["text"] = cleaned
                changed = True

        if pinned is not None:
            new_pinned = bool(pinned)
            if target["pinned"] != new_pinned:
                target["pinned"] = new_pinned
                changed = True

        if changed:
            try:
                self._save()
            except Exception:
                target["text"] = previous_text
                target["pinned"] = previous_pinned
                raise
        return target, self.get_sorted()

    def delete(self, memory_id: str) -> list[dict] | None:
        remaining = [item for item in self.items if item["id"] != memory_id]
        if len(remaining) == len(self.items):
            return None
        previous_items = self.items
        self.items = remaining
        try:
            self._save()
        except Exception:
            self.items = previous_items
            raise
        return self.get_sorted()

    def format_for_prompt(self, items: list[dict] | None = None) -> str:
        source = self.items if items is None else items
        if not source:
            return ""
        ordered = sorted(
            source,
            key=lambda m: (1 if m.get("pinned") else 0, m.get("created_at", "")),
            reverse=True,
        )[:MAX_PROMPT_MEMORIES]
        lines = [f"- {m['text']}" for m in ordered if _clean_text(m.get("text", ""))]
        if not lines:
            return ""
        return (
            "[CORE MEMORIES ABOUT ME]\n"
            "Remember these facts naturally when relevant (do not list them robotically):\n"
            + "\n".join(lines)
        )