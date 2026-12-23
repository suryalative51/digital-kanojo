"""
Minimal Multi-Slot Session Diary backed by a human-readable journal.json file.
Stores concise session recaps (pinned first, then newest) to keep long-term
continuity cheap on free-tier LLM token budgets.
"""

from datetime import datetime
import json
import os
from pathlib import Path
import uuid

MAX_ENTRIES = 20          # Total saved diary slots allowed in journal.json
MAX_TITLE_LENGTH = 60     # Short slot label shown in the sidebar
MAX_SUMMARY_LENGTH = 400  # 2–3 concise sentences per recap
MAX_PROMPT_ENTRIES = 3    # Top entries injected into system prompt


def _clean_text(raw: str) -> str:
    """Collapses newlines/tabs so a diary entry cannot break prompt formatting."""
    return " ".join(str(raw or "").strip().split())


def _default_title() -> str:
    return datetime.now().strftime("%b %d Session")


def _unique_id(existing_ids: set[str]) -> str:
    new_id = uuid.uuid4().hex[:8]
    while new_id in existing_ids:
        new_id = uuid.uuid4().hex[:8]
    return new_id


class JournalStore:
    def __init__(self, path: str | Path = "journal.json"):
        self.path = Path(path)
        self.items: list[dict] = self._load()

    def _backup_corrupt_file(self) -> None:
        """Renames a broken journal.json aside once so future saves never erase it."""
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        backup_path = self.path.with_name(f"{self.path.stem}.corrupt.{stamp}{self.path.suffix}")
        try:
            self.path.replace(backup_path)
            print(f"[Journal Warning] Backed up corrupt file to '{backup_path}'.")
        except OSError as exc:
            print(f"[Journal Warning] Could not back up corrupt file '{self.path}' ({exc}).")

    def _load(self) -> list[dict]:
        if not self.path.exists():
            return []

        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, list):
                print(f"[Journal Warning] '{self.path}' is not a JSON list; starting empty.")
                self._backup_corrupt_file()
                return []

            cleaned: list[dict] = []
            seen_ids: set[str] = set()
            for entry in data:
                if not isinstance(entry, dict):
                    continue
                summary = _clean_text(entry.get("summary", ""))[:MAX_SUMMARY_LENGTH]
                if not summary:
                    continue

                title = _clean_text(entry.get("title", ""))[:MAX_TITLE_LENGTH] or "Saved Session"
                raw_id = str(entry.get("id", "")).strip()
                item_id = raw_id if raw_id and raw_id not in seen_ids else _unique_id(seen_ids)
                seen_ids.add(item_id)

                now_iso = datetime.now().isoformat(timespec="seconds")
                created_at = str(entry.get("created_at") or now_iso)
                cleaned.append({
                    "id": item_id,
                    "title": title,
                    "summary": summary,
                    "pinned": entry.get("pinned") is True,
                    "created_at": created_at,
                    "updated_at": str(entry.get("updated_at") or created_at),
                })

            cleaned.sort(
                key=lambda item: (1 if item["pinned"] else 0, item["created_at"]),
                reverse=True,
            )
            return cleaned[:MAX_ENTRIES]

        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            print(f"[Journal Warning] Corrupt '{self.path}' ({exc}); starting empty.")
            self._backup_corrupt_file()
            return []
        except Exception as exc:
            print(f"[Journal Warning] Could not load '{self.path}' ({exc}); starting empty.")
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
        """Pinned entries first, then newest session date first."""
        return sorted(
            self.items,
            key=lambda e: (1 if e.get("pinned") else 0, e.get("created_at", "")),
            reverse=True,
        )

    def add(self, title: str, summary: str, pinned: bool = False) -> tuple[dict, list[dict]]:
        cleaned_summary = _clean_text(summary)
        if not cleaned_summary:
            raise ValueError("Diary summary cannot be empty.")
        if len(cleaned_summary) > MAX_SUMMARY_LENGTH:
            raise ValueError(f"Keep diary summaries under {MAX_SUMMARY_LENGTH} characters.")

        cleaned_title = _clean_text(title) or _default_title()
        if len(cleaned_title) > MAX_TITLE_LENGTH:
            raise ValueError(f"Keep diary titles under {MAX_TITLE_LENGTH} characters.")

        if len(self.items) >= MAX_ENTRIES:
            raise ValueError(f"Diary is full ({MAX_ENTRIES} max). Delete an old entry first.")

        now_iso = datetime.now().isoformat(timespec="seconds")
        entry = {
            "id": _unique_id({item["id"] for item in self.items}),
            "title": cleaned_title,
            "summary": cleaned_summary,
            "pinned": bool(pinned),
            "created_at": now_iso,
            "updated_at": now_iso,
        }
        self.items.append(entry)
        try:
            self._save()
        except Exception:
            self.items.pop()
            raise
        return entry, self.get_sorted()

    def update(
        self,
        entry_id: str,
        title: str | None = None,
        summary: str | None = None,
        pinned: bool | None = None,
    ) -> tuple[dict, list[dict]] | None:
        target = next((item for item in self.items if item["id"] == entry_id), None)
        if target is None:
            return None

        prev = dict(target)
        changed = False
        content_changed = False

        if title is not None:
            cleaned_title = _clean_text(title)
            if not cleaned_title:
                raise ValueError("Diary title cannot be empty.")
            if len(cleaned_title) > MAX_TITLE_LENGTH:
                raise ValueError(f"Keep diary titles under {MAX_TITLE_LENGTH} characters.")
            if target["title"] != cleaned_title:
                target["title"] = cleaned_title
                changed = True
                content_changed = True

        if summary is not None:
            cleaned_summary = _clean_text(summary)
            if not cleaned_summary:
                raise ValueError("Diary summary cannot be empty.")
            if len(cleaned_summary) > MAX_SUMMARY_LENGTH:
                raise ValueError(f"Keep diary summaries under {MAX_SUMMARY_LENGTH} characters.")
            if target["summary"] != cleaned_summary:
                target["summary"] = cleaned_summary
                changed = True
                content_changed = True

        if pinned is not None:
            new_pinned = bool(pinned)
            if target["pinned"] != new_pinned:
                target["pinned"] = new_pinned
                changed = True

        if content_changed:
            target["updated_at"] = datetime.now().isoformat(timespec="seconds")

        if changed:
            try:
                self._save()
            except Exception:
                target.clear()
                target.update(prev)
                raise
        return target, self.get_sorted()

    def delete(self, entry_id: str) -> list[dict] | None:
        remaining = [item for item in self.items if item["id"] != entry_id]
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
            key=lambda e: (1 if e.get("pinned") else 0, e.get("created_at", "")),
            reverse=True,
        )[:MAX_PROMPT_ENTRIES]
        lines = []
        for entry in ordered:
            summary = _clean_text(entry.get("summary", ""))
            if not summary:
                continue
            date_tag = str(entry.get("created_at", ""))[:10] or "Recent"
            title = _clean_text(entry.get("title", "")) or "Session"
            lines.append(f"- [{date_tag}] {title}: {summary}")
        if not lines:
            return ""
        return (
            "[RECENT DIARY]\n"
            "Short recaps of past sessions for continuity (bring up naturally only when relevant):\n"
            + "\n".join(lines)
        )