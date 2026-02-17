"""Wiki-link resolution: map Obsidian [[links]] to Notion page IDs.

The resolver is a thin layer over the state DB, providing:
  - Name-based lookup (case-insensitive filename matching)
  - Path-based lookup (full relative path match)
  - Caching to avoid repeated DB queries during a single sync pass
"""

from __future__ import annotations

import logging
import re
from typing import Any

from obsidian_notion_sync.state import StateDB

logger = logging.getLogger(__name__)

# Regex to strip Obsidian heading anchors: [[Note#Section]] -> Note
_HEADING_ANCHOR_RE = re.compile(r"#.*$")


class WikiLinkResolver:
    """Resolve Obsidian wiki-link targets to Notion page IDs."""

    def __init__(self, state_db: StateDB) -> None:
        self._db = state_db
        self._cache: dict[str, str | None] = {}
        self._build_index()

    def _build_index(self) -> None:
        """Pre-load all records into an in-memory index for fast lookup."""
        self._name_to_id: dict[str, str] = {}
        self._path_to_id: dict[str, str] = {}
        for rec in self._db.get_all_files():
            self._path_to_id[rec.relative_path.lower()] = rec.notion_page_id
            # Extract filename without extension
            basename = rec.relative_path.rsplit("/", 1)[-1]
            name = basename.rsplit(".", 1)[0] if "." in basename else basename
            # Store by lowered name; last-writer-wins for duplicates
            self._name_to_id[name.lower()] = rec.notion_page_id

    def refresh(self) -> None:
        """Rebuild the lookup index (call after creating new pages)."""
        self._cache.clear()
        self._build_index()

    def resolve(self, target: str) -> str | None:
        """Resolve a wiki-link target string to a Notion page ID.

        Handles:
          - [[Note Name]]          -> match by filename
          - [[folder/Note Name]]   -> match by path
          - [[Note Name#Section]]  -> strip anchor, match by name
          - [[Note Name|Alias]]    -> caller splits alias before calling
        """
        if target in self._cache:
            return self._cache[target]

        # Strip heading anchor
        clean = _HEADING_ANCHOR_RE.sub("", target).strip()
        if not clean:
            return None

        result = self._lookup(clean)
        self._cache[target] = result
        return result

    def _lookup(self, name: str) -> str | None:
        lowered = name.lower()

        # Try exact path match first (with .md extension)
        if not lowered.endswith(".md"):
            path_key = lowered + ".md"
        else:
            path_key = lowered
        if path_key in self._path_to_id:
            return self._path_to_id[path_key]

        # Try path without extension
        if lowered in self._path_to_id:
            return self._path_to_id[lowered]

        # Try filename-only match
        # The target might be just the note name, e.g. "My Note"
        name_key = lowered.rsplit("/", 1)[-1]
        if name_key.endswith(".md"):
            name_key = name_key[:-3]
        if name_key in self._name_to_id:
            return self._name_to_id[name_key]

        # Fall back: try DB directly (handles edge cases)
        page_id = self._db.get_page_id_by_note_name(name)
        return page_id

    def make_resolver_fn(self):
        """Return a simple callable(str) -> str|None for the markdown parser."""
        return self.resolve
