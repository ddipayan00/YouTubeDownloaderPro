"""A small, persistent record of finished downloads.

Pure Python (no Qt) so it can be unit-tested and used from a script. The file is
plain JSON; a missing or corrupt file simply starts an empty history rather than
stopping the app from launching.
"""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

MAX_ENTRIES = 1000


@dataclass
class HistoryEntry:
    title: str
    url: str
    path: str = ""
    quality: str = ""
    size_bytes: int = 0
    finished_at: float = field(default_factory=time.time)

    def matches(self, query: str) -> bool:
        query = query.strip().lower()
        if not query:
            return True
        return query in self.title.lower() or query in self.url.lower() or query in (
            Path(self.path).name.lower() if self.path else ""
        )

    @classmethod
    def from_dict(cls, data: dict) -> HistoryEntry | None:
        try:
            return cls(
                title=str(data.get("title") or ""),
                url=str(data["url"]),
                path=str(data.get("path") or ""),
                quality=str(data.get("quality") or ""),
                size_bytes=int(data.get("size_bytes") or 0),
                finished_at=float(data.get("finished_at") or 0.0),
            )
        except (KeyError, TypeError, ValueError):
            return None


class HistoryStore:
    """Newest-first list of :class:`HistoryEntry`, saved to ``path`` on every change."""

    def __init__(self, path: Path | str, limit: int = MAX_ENTRIES) -> None:
        self.path = Path(path)
        self.limit = max(1, limit)
        self._entries: list[HistoryEntry] = []
        self.load()

    # -- persistence -------------------------------------------------
    def load(self) -> None:
        self._entries = []
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as exc:
            log.warning("Ignoring unreadable history file %s: %s", self.path, exc)
            return
        if not isinstance(raw, list):
            return
        for item in raw:
            if isinstance(item, dict):
                entry = HistoryEntry.from_dict(item)
                if entry is not None:
                    self._entries.append(entry)
        self._entries = self._entries[: self.limit]

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(self.path.suffix + ".tmp")
            tmp.write_text(
                json.dumps([asdict(e) for e in self._entries], ensure_ascii=False, indent=1),
                encoding="utf-8",
            )
            os.replace(tmp, self.path)  # atomic: never leave a half-written file
        except OSError as exc:
            log.warning("Could not save history to %s: %s", self.path, exc)

    # -- queries -----------------------------------------------------
    @property
    def entries(self) -> list[HistoryEntry]:
        return list(self._entries)

    def __len__(self) -> int:
        return len(self._entries)

    def search(self, query: str) -> list[HistoryEntry]:
        return [e for e in self._entries if e.matches(query)]

    # -- changes -----------------------------------------------------
    def add(self, entry: HistoryEntry) -> None:
        # Re-downloading the same file moves it to the top instead of duplicating it.
        self._entries = [
            e for e in self._entries if not (e.url == entry.url and e.path == entry.path)
        ]
        self._entries.insert(0, entry)
        del self._entries[self.limit :]
        self.save()

    def remove(self, entry: HistoryEntry) -> None:
        self._entries = [e for e in self._entries if e is not entry]
        self.save()

    def replace(self, entries: list[HistoryEntry]) -> None:
        """Swap in a whole list at once (used to undo a clear)."""
        self._entries = list(entries)[: self.limit]
        self.save()

    def clear(self) -> None:
        self._entries = []
        self.save()
