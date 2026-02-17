"""Data models used across the sync tool."""

from __future__ import annotations

import enum
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field


class SyncAction(str, enum.Enum):
    """What happened to a file during sync."""

    CREATED = "created"
    UPDATED = "updated"
    SKIPPED = "skipped"
    ARCHIVED = "archived"
    RENAMED = "renamed"
    ERROR = "error"


class FrontmatterData(BaseModel):
    """Parsed YAML frontmatter from a markdown note."""

    title: str | None = None
    tags: list[str] = Field(default_factory=list)
    status: str | None = None
    type: str | None = None
    date: str | None = None
    created: str | None = None
    updated: str | None = None
    attendees: list[str] = Field(default_factory=list)
    project: str | None = None
    extra: dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def from_raw(cls, raw: dict[str, Any]) -> FrontmatterData:
        """Build from a raw frontmatter dict, capturing unknown keys in extra."""
        known = {
            "title", "tags", "status", "type", "date",
            "created", "updated", "attendees", "project",
        }
        known_vals: dict[str, Any] = {}
        extra: dict[str, Any] = {}
        for k, v in raw.items():
            if k in known:
                known_vals[k] = v
            else:
                extra[k] = v
        # Normalise tags: might be a string, list, or None
        tags = known_vals.get("tags")
        if tags is None:
            known_vals["tags"] = []
        elif isinstance(tags, str):
            known_vals["tags"] = [t.strip() for t in tags.split(",") if t.strip()]
        # Normalise attendees: strip wiki-link syntax
        attendees = known_vals.get("attendees")
        if attendees is None:
            known_vals["attendees"] = []
        elif isinstance(attendees, list):
            cleaned = []
            for a in attendees:
                a_str = str(a).strip().strip("[").strip("]")
                if a_str:
                    cleaned.append(a_str)
            known_vals["attendees"] = cleaned
        # Coerce date fields to strings
        for date_field in ("date", "created", "updated"):
            val = known_vals.get(date_field)
            if val is not None and not isinstance(val, str):
                known_vals[date_field] = str(val)
        return cls(**known_vals, extra=extra)


class VaultFile(BaseModel):
    """A markdown file discovered in the vault."""

    absolute_path: Path
    relative_path: str  # relative to vault root, forward-slash separated
    content: str
    frontmatter: FrontmatterData
    content_hash: str  # SHA-256 hex digest of normalised content
    inode: int = 0  # for rename detection


class SyncRecord(BaseModel):
    """A row from the sync state database."""

    relative_path: str
    notion_page_id: str
    content_hash: str
    last_synced: str  # ISO-8601
    inode: int = 0
    parent_path: str = ""  # parent folder relative path


class FolderRecord(BaseModel):
    """A row from the folder_pages table."""

    relative_folder: str
    notion_page_id: str


class SyncResult(BaseModel):
    """Counters for the sync run summary."""

    created: int = 0
    updated: int = 0
    skipped: int = 0
    archived: int = 0
    renamed: int = 0
    errors: int = 0
    error_details: list[str] = Field(default_factory=list)

    @property
    def total_processed(self) -> int:
        return self.created + self.updated + self.skipped + self.archived + self.renamed + self.errors


class PageMeta(BaseModel):
    """Metadata block that gets rendered at the top of each Notion page."""

    source_path: str
    last_synced: str
    content_hash: str
    tags: list[str] = Field(default_factory=list)
    status: str | None = None
    note_type: str | None = None
    date: str | None = None
