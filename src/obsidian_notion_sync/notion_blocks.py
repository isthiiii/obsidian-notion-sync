"""Pure functions that build Notion API block and rich-text structures.

Every function here returns plain dicts ready for the Notion API.
No network calls -- all testable in isolation.

Notion API reference quirks documented inline.
"""

from __future__ import annotations

import re
from typing import Any

# Notion limits: max 100 blocks per append request, max 2000 chars per rich_text segment
MAX_BLOCKS_PER_REQUEST = 100
MAX_RICH_TEXT_LENGTH = 2000

# Callout icon mapping for Obsidian admonitions
CALLOUT_ICONS: dict[str, str] = {
    "info": "ℹ️",
    "note": "📝",
    "tip": "💡",
    "hint": "💡",
    "important": "❗",
    "warning": "⚠️",
    "caution": "⚠️",
    "danger": "🔴",
    "bug": "🐛",
    "example": "📋",
    "quote": "💬",
    "abstract": "📄",
    "summary": "📄",
    "tldr": "📄",
    "success": "✅",
    "check": "✅",
    "done": "✅",
    "question": "❓",
    "help": "❓",
    "faq": "❓",
    "failure": "❌",
    "fail": "❌",
    "missing": "❌",
}

# Note-type to icon mapping for page icons
NOTE_TYPE_ICONS: dict[str, str] = {
    "daily": "📅",
    "meeting": "🤝",
    "project": "📁",
    "person": "👤",
    "weekly-summary": "📊",
    "review": "🔍",
}


# ---------------------------------------------------------------
# Rich text helpers
# ---------------------------------------------------------------


def rich_text_segment(
    text: str,
    bold: bool = False,
    italic: bool = False,
    strikethrough: bool = False,
    underline: bool = False,
    code: bool = False,
    link: str | None = None,
    color: str = "default",
) -> dict[str, Any]:
    """Build a single Notion rich_text object."""
    annotations = {
        "bold": bold,
        "italic": italic,
        "strikethrough": strikethrough,
        "underline": underline,
        "code": code,
        "color": color,
    }
    segment: dict[str, Any] = {
        "type": "text",
        "text": {"content": text},
        "annotations": annotations,
    }
    if link:
        segment["text"]["link"] = {"url": link}
    return segment


def mention_page(page_id: str, text: str | None = None) -> dict[str, Any]:
    """Build a rich_text mention linking to a Notion page."""
    return {
        "type": "mention",
        "mention": {
            "type": "page",
            "page": {"id": page_id},
        },
    }


def split_rich_text(segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Split any rich_text segment that exceeds the 2000-char API limit."""
    result: list[dict[str, Any]] = []
    for seg in segments:
        if seg.get("type") != "text":
            result.append(seg)
            continue
        content = seg["text"]["content"]
        if len(content) <= MAX_RICH_TEXT_LENGTH:
            result.append(seg)
            continue
        # Split into chunks preserving annotations and link
        for i in range(0, len(content), MAX_RICH_TEXT_LENGTH):
            chunk = content[i : i + MAX_RICH_TEXT_LENGTH]
            new_seg = {
                "type": "text",
                "text": {"content": chunk},
                "annotations": dict(seg["annotations"]),
            }
            if seg["text"].get("link"):
                new_seg["text"]["link"] = seg["text"]["link"]
            result.append(new_seg)
    return result


# ---------------------------------------------------------------
# Block builders
# ---------------------------------------------------------------


def heading_block(level: int, rich_text: list[dict]) -> dict[str, Any]:
    """Heading 1, 2, or 3. Notion only supports three levels; deeper maps to 3."""
    level = min(max(level, 1), 3)
    key = f"heading_{level}"
    return {
        "object": "block",
        "type": key,
        key: {"rich_text": split_rich_text(rich_text)},
    }


def paragraph_block(rich_text: list[dict]) -> dict[str, Any]:
    return {
        "object": "block",
        "type": "paragraph",
        "paragraph": {"rich_text": split_rich_text(rich_text)},
    }


def bulleted_list_item(
    rich_text: list[dict], children: list[dict] | None = None
) -> dict[str, Any]:
    block: dict[str, Any] = {
        "object": "block",
        "type": "bulleted_list_item",
        "bulleted_list_item": {"rich_text": split_rich_text(rich_text)},
    }
    if children:
        block["bulleted_list_item"]["children"] = children
    return block


def numbered_list_item(
    rich_text: list[dict], children: list[dict] | None = None
) -> dict[str, Any]:
    block: dict[str, Any] = {
        "object": "block",
        "type": "numbered_list_item",
        "numbered_list_item": {"rich_text": split_rich_text(rich_text)},
    }
    if children:
        block["numbered_list_item"]["children"] = children
    return block


def to_do_block(
    rich_text: list[dict], checked: bool = False
) -> dict[str, Any]:
    return {
        "object": "block",
        "type": "to_do",
        "to_do": {
            "rich_text": split_rich_text(rich_text),
            "checked": checked,
        },
    }


def code_block(code: str, language: str = "plain text") -> dict[str, Any]:
    """Code block. Language must be a Notion-recognized language string."""
    # Notion language names are lowercase; map common aliases
    lang_map = {
        "js": "javascript",
        "ts": "typescript",
        "py": "python",
        "rb": "ruby",
        "sh": "shell",
        "bash": "shell",
        "zsh": "shell",
        "yml": "yaml",
        "": "plain text",
    }
    language = lang_map.get(language.lower(), language.lower())
    # Cap code at 2000 chars per rich_text element
    segments = []
    for i in range(0, len(code), MAX_RICH_TEXT_LENGTH):
        segments.append(rich_text_segment(code[i : i + MAX_RICH_TEXT_LENGTH]))
    return {
        "object": "block",
        "type": "code",
        "code": {
            "rich_text": segments,
            "language": language,
        },
    }


def quote_block(rich_text: list[dict]) -> dict[str, Any]:
    return {
        "object": "block",
        "type": "quote",
        "quote": {"rich_text": split_rich_text(rich_text)},
    }


def callout_block(
    rich_text: list[dict],
    icon: str = "💡",
    children: list[dict] | None = None,
) -> dict[str, Any]:
    block: dict[str, Any] = {
        "object": "block",
        "type": "callout",
        "callout": {
            "rich_text": split_rich_text(rich_text),
            "icon": {"type": "emoji", "emoji": icon},
        },
    }
    if children:
        block["callout"]["children"] = children
    return block


def divider_block() -> dict[str, Any]:
    return {"object": "block", "type": "divider", "divider": {}}


def table_block(header_row: list[str], data_rows: list[list[str]]) -> dict[str, Any]:
    """Build a Notion table block with rows.

    Notion tables require the column count up front and all rows as children.
    """
    col_count = len(header_row) if header_row else (len(data_rows[0]) if data_rows else 0)
    if col_count == 0:
        return paragraph_block([rich_text_segment("(empty table)")])

    def _row(cells: list[str]) -> dict[str, Any]:
        # Pad or truncate to col_count
        padded = (cells + [""] * col_count)[:col_count]
        return {
            "type": "table_row",
            "table_row": {
                "cells": [[rich_text_segment(c)] for c in padded],
            },
        }

    rows = []
    if header_row:
        rows.append(_row(header_row))
    for dr in data_rows:
        rows.append(_row(dr))

    return {
        "object": "block",
        "type": "table",
        "table": {
            "table_width": col_count,
            "has_column_header": bool(header_row),
            "has_row_header": False,
            "children": rows,
        },
    }


def image_block(url: str, caption: str = "") -> dict[str, Any]:
    """External image block. URL must be publicly accessible HTTPS."""
    block: dict[str, Any] = {
        "object": "block",
        "type": "image",
        "image": {
            "type": "external",
            "external": {"url": url},
        },
    }
    if caption:
        block["image"]["caption"] = [rich_text_segment(caption)]
    return block


def bookmark_block(url: str, caption: str = "") -> dict[str, Any]:
    block: dict[str, Any] = {
        "object": "block",
        "type": "bookmark",
        "bookmark": {"url": url},
    }
    if caption:
        block["bookmark"]["caption"] = [rich_text_segment(caption)]
    return block


def toggle_block(rich_text: list[dict], children: list[dict] | None = None) -> dict[str, Any]:
    block: dict[str, Any] = {
        "object": "block",
        "type": "toggle",
        "toggle": {"rich_text": split_rich_text(rich_text)},
    }
    if children:
        block["toggle"]["children"] = children
    return block


# ---------------------------------------------------------------
# Metadata header block
# ---------------------------------------------------------------


def metadata_callout(
    source_path: str,
    last_synced: str,
    content_hash: str,
    tags: list[str] | None = None,
    status: str | None = None,
    note_type: str | None = None,
    date: str | None = None,
) -> dict[str, Any]:
    """Build a callout block summarising sync metadata at the top of the page."""
    lines = [f"Source: {source_path}"]
    if date:
        lines.append(f"Date: {date}")
    if note_type:
        lines.append(f"Type: {note_type}")
    if status:
        lines.append(f"Status: {status}")
    if tags:
        lines.append(f"Tags: {', '.join(tags)}")
    lines.append(f"Synced: {last_synced}")
    lines.append(f"Hash: {content_hash[:12]}...")

    text = "\n".join(lines)
    return callout_block(
        rich_text=[rich_text_segment(text)],
        icon="🔗",
    )


# ---------------------------------------------------------------
# Chunking for API limits
# ---------------------------------------------------------------


def chunk_blocks(blocks: list[dict], size: int = MAX_BLOCKS_PER_REQUEST) -> list[list[dict]]:
    """Split a flat list of blocks into chunks of at most `size`."""
    return [blocks[i : i + size] for i in range(0, len(blocks), size)]
