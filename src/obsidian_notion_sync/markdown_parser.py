"""Convert Obsidian-flavoured Markdown into Notion API block structures.

Pipeline:
  1. Strip YAML frontmatter (handled upstream by python-frontmatter).
  2. Tokenize with markdown-it-py (CommonMark + extensions).
  3. Walk the token stream and emit Notion block dicts via notion_blocks.py.

Obsidian-specific constructs handled:
  - Wiki links: [[Note]] and [[Note|Alias]]
  - Embeds: ![[Note]]
  - Callouts/admonitions: > [!type] Title
  - Task lists: - [ ] / - [x]
"""

from __future__ import annotations

import logging
import re
from typing import Any, Callable

import frontmatter
from markdown_it import MarkdownIt
from mdit_py_plugins.tasklists import tasklists_plugin

from obsidian_notion_sync.models import FrontmatterData
from obsidian_notion_sync.notion_blocks import (
    bookmark_block,
    bulleted_list_item,
    callout_block,
    code_block,
    divider_block,
    heading_block,
    image_block,
    numbered_list_item,
    paragraph_block,
    quote_block,
    rich_text_segment,
    table_block,
    to_do_block,
    CALLOUT_ICONS,
)

logger = logging.getLogger(__name__)

# Regex for Obsidian wiki links: [[target]] or [[target|alias]]
_WIKI_LINK_RE = re.compile(r"\[\[([^\]|]+?)(?:\|([^\]]+?))?\]\]")
# Regex for Obsidian embeds: ![[target]]
_EMBED_RE = re.compile(r"!\[\[([^\]]+?)\]\]")
# Regex for Obsidian callout syntax: > [!type] optional title
_CALLOUT_RE = re.compile(r"^\[!(\w+)\]\s*(.*)")


# ---------------------------------------------------------------
# Top-level API
# ---------------------------------------------------------------


def parse_markdown_file(
    raw_text: str,
    wiki_link_resolver: Callable[[str], str | None] | None = None,
) -> tuple[FrontmatterData, list[dict[str, Any]]]:
    """Parse a full markdown file (with frontmatter) into Notion blocks.

    Parameters
    ----------
    raw_text:
        Complete file contents including YAML frontmatter.
    wiki_link_resolver:
        Optional callback: given a note name, returns a Notion page ID or None.
        Used to convert [[wiki links]] into Notion page mentions.

    Returns
    -------
    (frontmatter_data, blocks)
    """
    post = frontmatter.loads(raw_text)
    fm = FrontmatterData.from_raw(dict(post.metadata))
    body = post.content

    blocks = parse_markdown_body(body, wiki_link_resolver)
    return fm, blocks


def parse_markdown_body(
    body: str,
    wiki_link_resolver: Callable[[str], str | None] | None = None,
) -> list[dict[str, Any]]:
    """Parse a markdown body (no frontmatter) into Notion blocks."""
    md = MarkdownIt("commonmark", {"typographer": False})
    tasklists_plugin(md)
    # Enable tables
    md.enable("table")

    tokens = md.parse(body)
    converter = _TokenConverter(wiki_link_resolver or (lambda _: None))
    return converter.convert(tokens)


# ---------------------------------------------------------------
# Internal converter
# ---------------------------------------------------------------


class _TokenConverter:
    """Walks markdown-it tokens and produces Notion blocks."""

    def __init__(self, wiki_link_resolver: Callable[[str], str | None]) -> None:
        self._resolve_wiki = wiki_link_resolver
        self._blocks: list[dict[str, Any]] = []

    def convert(self, tokens: list) -> list[dict[str, Any]]:
        self._blocks = []
        i = 0
        while i < len(tokens):
            i = self._process_token(tokens, i)
        return self._blocks

    def _process_token(self, tokens: list, i: int) -> int:
        """Process token at index i, return next index to process."""
        tok = tokens[i]
        tag = tok.type

        # --- Headings ---
        if tag == "heading_open":
            level = int(tok.tag[1])  # h1 -> 1
            inline_tok = tokens[i + 1]  # heading content (inline)
            rt = self._inline_to_rich_text(inline_tok)
            self._blocks.append(heading_block(level, rt))
            return i + 3  # heading_open, inline, heading_close

        # --- Paragraphs ---
        if tag == "paragraph_open":
            inline_tok = tokens[i + 1]
            # Check if this paragraph is inside a blockquote and is a callout
            # (handled at the blockquote level below)
            rt = self._inline_to_rich_text(inline_tok)
            if rt:
                self._blocks.append(paragraph_block(rt))
            return i + 3  # paragraph_open, inline, paragraph_close

        # --- Bullet lists ---
        if tag == "bullet_list_open":
            end = _find_close(tokens, i, "bullet_list_open", "bullet_list_close")
            items = self._parse_list_items(tokens, i + 1, end, ordered=False)
            self._blocks.extend(items)
            return end + 1

        # --- Ordered lists ---
        if tag == "ordered_list_open":
            end = _find_close(tokens, i, "ordered_list_open", "ordered_list_close")
            items = self._parse_list_items(tokens, i + 1, end, ordered=True)
            self._blocks.extend(items)
            return end + 1

        # --- Blockquotes (including callout detection) ---
        if tag == "blockquote_open":
            end = _find_close(tokens, i, "blockquote_open", "blockquote_close")
            blocks = self._parse_blockquote(tokens, i + 1, end)
            self._blocks.extend(blocks)
            return end + 1

        # --- Code blocks (fenced) ---
        if tag == "fence":
            lang = tok.info.strip() if tok.info else "plain text"
            self._blocks.append(code_block(tok.content.rstrip("\n"), lang))
            return i + 1

        # --- Code blocks (indented) ---
        if tag == "code_block":
            self._blocks.append(code_block(tok.content.rstrip("\n")))
            return i + 1

        # --- Horizontal rule ---
        if tag == "hr":
            self._blocks.append(divider_block())
            return i + 1

        # --- HTML blocks (pass through as code) ---
        if tag == "html_block":
            self._blocks.append(code_block(tok.content.strip(), "html"))
            return i + 1

        # --- Tables ---
        if tag == "table_open":
            end = _find_close(tokens, i, "table_open", "table_close")
            tbl = self._parse_table(tokens, i + 1, end)
            self._blocks.append(tbl)
            return end + 1

        # Fallback: skip unrecognised tokens
        logger.debug("Skipping unhandled token type: %s", tag)
        return i + 1

    # ---------------------------------------------------------------
    # Inline -> rich_text array
    # ---------------------------------------------------------------

    def _inline_to_rich_text(self, token) -> list[dict[str, Any]]:
        """Convert an inline token (with children) to a Notion rich_text array."""
        if not token.children:
            # Might have raw content (e.g. text token at top level)
            content = token.content or ""
            return self._process_text_with_wiki_links(content)

        segments: list[dict[str, Any]] = []
        bold = False
        italic = False
        strikethrough = False
        code = False
        link_href: str | None = None

        children = token.children
        j = 0
        while j < len(children):
            child = children[j]

            if child.type == "text":
                text = child.content
                # Process wiki links and embeds within text
                parts = self._process_text_with_wiki_links(
                    text, bold=bold, italic=italic, strikethrough=strikethrough, link=link_href,
                )
                segments.extend(parts)

            elif child.type == "softbreak" or child.type == "hardbreak":
                segments.append(rich_text_segment("\n", bold=bold, italic=italic))

            elif child.type == "code_inline":
                segments.append(rich_text_segment(child.content, code=True))

            elif child.type == "strong_open":
                bold = True
            elif child.type == "strong_close":
                bold = False

            elif child.type == "em_open":
                italic = True
            elif child.type == "em_close":
                italic = False

            elif child.type == "s_open":
                strikethrough = True
            elif child.type == "s_close":
                strikethrough = False

            elif child.type == "link_open":
                link_href = child.attrGet("href")
            elif child.type == "link_close":
                link_href = None

            elif child.type == "image":
                # Inline image -> separate image block can't be nested in rich_text,
                # so we render it as a link
                src = child.attrGet("src") or ""
                alt = child.content or child.attrGet("alt") or src
                if src.startswith("http"):
                    segments.append(rich_text_segment(f"[{alt}]", link=src))
                else:
                    segments.append(rich_text_segment(f"(image: {alt})"))

            elif child.type == "html_inline":
                # Tasklist plugin emits checkboxes as html_inline; skip those
                content_lower = child.content.lower()
                if "task-list-item-checkbox" in content_lower:
                    pass  # handled at list-item level
                else:
                    segments.append(rich_text_segment(child.content))

            else:
                # Unknown inline token -- just dump its content
                if child.content:
                    segments.append(rich_text_segment(child.content))

            j += 1

        return segments

    def _process_text_with_wiki_links(
        self,
        text: str,
        bold: bool = False,
        italic: bool = False,
        strikethrough: bool = False,
        link: str | None = None,
    ) -> list[dict[str, Any]]:
        """Split text on wiki-link and embed patterns, resolving where possible."""
        segments: list[dict[str, Any]] = []
        # Combined pattern: match embeds first (they start with !)
        combined = re.compile(r"(!\[\[([^\]]+?)\]\]|\[\[([^\]|]+?)(?:\|([^\]]+?))?\]\])")

        last_end = 0
        for m in combined.finditer(text):
            # Text before the match
            before = text[last_end : m.start()]
            if before:
                segments.append(
                    rich_text_segment(before, bold=bold, italic=italic,
                                      strikethrough=strikethrough, link=link)
                )

            if m.group(2):
                # Embed: ![[target]]
                target = m.group(2)
                page_id = self._resolve_wiki(target)
                if page_id:
                    notion_url = f"https://www.notion.so/{page_id.replace('-', '')}"
                    segments.append(
                        rich_text_segment(f"📎 {target}", bold=True, link=notion_url)
                    )
                else:
                    segments.append(
                        rich_text_segment(f"📎 {target}", bold=True, italic=True)
                    )
            elif m.group(3):
                # Wiki link: [[target]] or [[target|alias]]
                target = m.group(3)
                alias = m.group(4) or target
                page_id = self._resolve_wiki(target)
                if page_id:
                    notion_url = f"https://www.notion.so/{page_id.replace('-', '')}"
                    segments.append(
                        rich_text_segment(alias, link=notion_url, bold=bold, italic=italic)
                    )
                else:
                    # Unresolved -- render as styled text
                    segments.append(
                        rich_text_segment(alias, bold=bold, italic=True,
                                          strikethrough=strikethrough)
                    )

            last_end = m.end()

        # Trailing text after last match
        remainder = text[last_end:]
        if remainder:
            segments.append(
                rich_text_segment(remainder, bold=bold, italic=italic,
                                  strikethrough=strikethrough, link=link)
            )

        return segments

    # ---------------------------------------------------------------
    # List items
    # ---------------------------------------------------------------

    def _parse_list_items(
        self, tokens: list, start: int, end: int, ordered: bool
    ) -> list[dict[str, Any]]:
        """Parse list_item tokens between start..end into Notion list blocks."""
        items: list[dict[str, Any]] = []
        i = start
        while i < end:
            tok = tokens[i]
            if tok.type == "list_item_open":
                item_end = _find_close(tokens, i, "list_item_open", "list_item_close")
                item = self._parse_single_list_item(tokens, i, item_end, ordered)
                if item:
                    items.append(item)
                i = item_end + 1
            else:
                i += 1
        return items

    def _parse_single_list_item(
        self, tokens: list, start: int, end: int, ordered: bool
    ) -> dict[str, Any] | None:
        """Parse a single list item, including any nested content."""
        # Check for task list
        open_tok = tokens[start]
        is_task = False
        checked = False

        # markdown-it tasklists plugin adds markup to the first paragraph
        # and may set attrGet("class") to "task-list-item"
        # We detect by looking at content starting with [ ] or [x]
        rich_text: list[dict[str, Any]] = []
        children: list[dict[str, Any]] = []

        i = start + 1
        first_paragraph = True
        while i < end:
            tok = tokens[i]

            if tok.type == "paragraph_open":
                inline_tok = tokens[i + 1]

                # Detect tasklist plugin checkbox: the inline token's children
                # will start with an html_inline containing <input ... checkbox>
                if first_paragraph and inline_tok.children:
                    first_child = inline_tok.children[0]
                    if (
                        first_child.type == "html_inline"
                        and "task-list-item-checkbox" in (first_child.content or "").lower()
                    ):
                        is_task = True
                        checked = 'checked="checked"' in (first_child.content or "").lower()

                rt = self._inline_to_rich_text(inline_tok)

                if first_paragraph:
                    first_paragraph = False
                    # Also check for raw [ ]/[x] markers (in case plugin is disabled)
                    if not is_task and rt and rt[0].get("type") == "text":
                        content = rt[0]["text"]["content"]
                        if content.startswith("[ ] ") or content.startswith("[x] ") or content.startswith("[X] "):
                            is_task = True
                            checked = content[1].lower() == "x"
                            rt[0]["text"]["content"] = content[4:]
                            if not rt[0]["text"]["content"] and len(rt) > 1:
                                rt = rt[1:]
                    rich_text = rt
                else:
                    # Additional paragraphs in this list item become children
                    if rt:
                        children.append(paragraph_block(rt))
                i += 3  # paragraph_open, inline, paragraph_close

            elif tok.type == "bullet_list_open":
                sub_end = _find_close(tokens, i, "bullet_list_open", "bullet_list_close")
                sub_items = self._parse_list_items(tokens, i + 1, sub_end, ordered=False)
                children.extend(sub_items)
                i = sub_end + 1

            elif tok.type == "ordered_list_open":
                sub_end = _find_close(tokens, i, "ordered_list_open", "ordered_list_close")
                sub_items = self._parse_list_items(tokens, i + 1, sub_end, ordered=True)
                children.extend(sub_items)
                i = sub_end + 1

            else:
                i += 1

        if not rich_text:
            return None

        # Notion API quirk: children in a create-page request can only go 2 levels deep.
        # We flatten deeper children into the parent's children list here and let the
        # API client handle multi-request nesting if needed.

        if is_task:
            return to_do_block(rich_text, checked=checked)

        if ordered:
            return numbered_list_item(rich_text, children=children or None)
        return bulleted_list_item(rich_text, children=children or None)

    # ---------------------------------------------------------------
    # Blockquotes / Callouts
    # ---------------------------------------------------------------

    def _parse_blockquote(
        self, tokens: list, start: int, end: int
    ) -> list[dict[str, Any]]:
        """Parse blockquote content, detecting Obsidian callout syntax."""
        # Collect all inline text from paragraphs inside the blockquote
        all_rich_text: list[dict[str, Any]] = []
        children_blocks: list[dict[str, Any]] = []
        is_first_para = True
        callout_type: str | None = None
        callout_title: str | None = None

        i = start
        while i < end:
            tok = tokens[i]

            if tok.type == "paragraph_open":
                inline_tok = tokens[i + 1]
                rt = self._inline_to_rich_text(inline_tok)

                if is_first_para:
                    is_first_para = False
                    # Check for callout syntax: [!type] Title
                    first_text = ""
                    if rt and rt[0].get("type") == "text":
                        first_text = rt[0]["text"]["content"]

                    callout_match = _CALLOUT_RE.match(first_text)
                    if callout_match:
                        callout_type = callout_match.group(1).lower()
                        callout_title = callout_match.group(2).strip()
                        # Rewrite the first segment to just the title (or type if no title)
                        remainder = first_text[callout_match.end():]
                        title_text = callout_title or callout_type.capitalize()
                        rt[0]["text"]["content"] = title_text + remainder
                        all_rich_text = rt
                    else:
                        all_rich_text = rt
                else:
                    # Subsequent paragraphs become children of the callout/quote
                    if rt:
                        children_blocks.append(paragraph_block(rt))
                i += 3

            elif tok.type == "blockquote_open":
                sub_end = _find_close(tokens, i, "blockquote_open", "blockquote_close")
                sub_blocks = self._parse_blockquote(tokens, i + 1, sub_end)
                children_blocks.extend(sub_blocks)
                i = sub_end + 1

            elif tok.type == "bullet_list_open":
                sub_end = _find_close(tokens, i, "bullet_list_open", "bullet_list_close")
                items = self._parse_list_items(tokens, i + 1, sub_end, ordered=False)
                children_blocks.extend(items)
                i = sub_end + 1

            elif tok.type == "ordered_list_open":
                sub_end = _find_close(tokens, i, "ordered_list_open", "ordered_list_close")
                items = self._parse_list_items(tokens, i + 1, sub_end, ordered=True)
                children_blocks.extend(items)
                i = sub_end + 1

            else:
                i += 1

        if callout_type:
            icon = CALLOUT_ICONS.get(callout_type, "💡")
            return [callout_block(all_rich_text, icon=icon, children=children_blocks or None)]
        else:
            # Plain blockquote
            block = quote_block(all_rich_text)
            # Notion quote blocks don't support children in the same way,
            # so append children as separate blocks after the quote
            return [block] + children_blocks

    # ---------------------------------------------------------------
    # Tables
    # ---------------------------------------------------------------

    def _parse_table(self, tokens: list, start: int, end: int) -> dict[str, Any]:
        """Parse a markdown-it table into a Notion table block."""
        header_row: list[str] = []
        data_rows: list[list[str]] = []
        in_header = False
        in_body = False
        current_row: list[str] = []

        i = start
        while i < end:
            tok = tokens[i]

            if tok.type == "thead_open":
                in_header = True
            elif tok.type == "thead_close":
                in_header = False
            elif tok.type == "tbody_open":
                in_body = True
            elif tok.type == "tbody_close":
                in_body = False
            elif tok.type == "tr_open":
                current_row = []
            elif tok.type == "tr_close":
                if in_header:
                    header_row = current_row
                else:
                    data_rows.append(current_row)
            elif tok.type == "th_open" or tok.type == "td_open":
                # Next token should be inline with cell content
                if i + 1 < end and tokens[i + 1].type == "inline":
                    current_row.append(tokens[i + 1].content)
                    i += 1  # skip the inline token
                else:
                    current_row.append("")
            i += 1

        return table_block(header_row, data_rows)


# ---------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------


def _find_close(tokens: list, start: int, open_type: str, close_type: str) -> int:
    """Find the matching close token for a given open token."""
    depth = 0
    for i in range(start, len(tokens)):
        if tokens[i].type == open_type:
            depth += 1
        elif tokens[i].type == close_type:
            depth -= 1
            if depth == 0:
                return i
    # Fallback: return last token
    return len(tokens) - 1
