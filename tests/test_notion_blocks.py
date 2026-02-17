"""Tests for notion_blocks.py -- pure block-building functions."""

import pytest

from obsidian_notion_sync.notion_blocks import (
    MAX_RICH_TEXT_LENGTH,
    bulleted_list_item,
    callout_block,
    chunk_blocks,
    code_block,
    divider_block,
    heading_block,
    image_block,
    metadata_callout,
    numbered_list_item,
    paragraph_block,
    quote_block,
    rich_text_segment,
    split_rich_text,
    table_block,
    to_do_block,
)


class TestRichTextSegment:
    def test_plain_text(self):
        seg = rich_text_segment("hello")
        assert seg["type"] == "text"
        assert seg["text"]["content"] == "hello"
        assert seg["annotations"]["bold"] is False
        assert seg["annotations"]["code"] is False

    def test_bold_italic(self):
        seg = rich_text_segment("styled", bold=True, italic=True)
        assert seg["annotations"]["bold"] is True
        assert seg["annotations"]["italic"] is True

    def test_with_link(self):
        seg = rich_text_segment("click", link="https://example.com")
        assert seg["text"]["link"]["url"] == "https://example.com"

    def test_code_annotation(self):
        seg = rich_text_segment("var", code=True)
        assert seg["annotations"]["code"] is True


class TestSplitRichText:
    def test_short_text_unchanged(self):
        segments = [rich_text_segment("short")]
        result = split_rich_text(segments)
        assert len(result) == 1
        assert result[0]["text"]["content"] == "short"

    def test_long_text_split(self):
        long = "x" * (MAX_RICH_TEXT_LENGTH + 500)
        segments = [rich_text_segment(long, bold=True)]
        result = split_rich_text(segments)
        assert len(result) == 2
        assert len(result[0]["text"]["content"]) == MAX_RICH_TEXT_LENGTH
        assert len(result[1]["text"]["content"]) == 500
        assert result[0]["annotations"]["bold"] is True
        assert result[1]["annotations"]["bold"] is True

    def test_mention_passthrough(self):
        mention = {"type": "mention", "mention": {"type": "page", "page": {"id": "abc"}}}
        result = split_rich_text([mention])
        assert len(result) == 1
        assert result[0]["type"] == "mention"


class TestBlockBuilders:
    def test_heading(self):
        rt = [rich_text_segment("Title")]
        block = heading_block(1, rt)
        assert block["type"] == "heading_1"
        assert block["heading_1"]["rich_text"][0]["text"]["content"] == "Title"

    def test_heading_clamped(self):
        assert heading_block(5, [rich_text_segment("deep")])["type"] == "heading_3"
        assert heading_block(0, [rich_text_segment("zero")])["type"] == "heading_1"

    def test_paragraph(self):
        block = paragraph_block([rich_text_segment("body")])
        assert block["type"] == "paragraph"

    def test_bulleted_list(self):
        block = bulleted_list_item([rich_text_segment("item")])
        assert block["type"] == "bulleted_list_item"
        assert "children" not in block["bulleted_list_item"]

    def test_bulleted_list_with_children(self):
        child = paragraph_block([rich_text_segment("sub")])
        block = bulleted_list_item([rich_text_segment("parent")], children=[child])
        assert len(block["bulleted_list_item"]["children"]) == 1

    def test_numbered_list(self):
        block = numbered_list_item([rich_text_segment("first")])
        assert block["type"] == "numbered_list_item"

    def test_todo_unchecked(self):
        block = to_do_block([rich_text_segment("task")])
        assert block["type"] == "to_do"
        assert block["to_do"]["checked"] is False

    def test_todo_checked(self):
        block = to_do_block([rich_text_segment("done")], checked=True)
        assert block["to_do"]["checked"] is True

    def test_code_block(self):
        block = code_block("print('hi')", "python")
        assert block["type"] == "code"
        assert block["code"]["language"] == "python"
        assert block["code"]["rich_text"][0]["text"]["content"] == "print('hi')"

    def test_code_block_language_alias(self):
        block = code_block("x", "js")
        assert block["code"]["language"] == "javascript"

    def test_quote(self):
        block = quote_block([rich_text_segment("wise words")])
        assert block["type"] == "quote"

    def test_callout(self):
        block = callout_block([rich_text_segment("note")], icon="📝")
        assert block["type"] == "callout"
        assert block["callout"]["icon"]["emoji"] == "📝"

    def test_divider(self):
        block = divider_block()
        assert block["type"] == "divider"

    def test_table(self):
        block = table_block(["Name", "Age"], [["Alice", "30"], ["Bob", "25"]])
        assert block["type"] == "table"
        assert block["table"]["table_width"] == 2
        assert block["table"]["has_column_header"] is True
        assert len(block["table"]["children"]) == 3  # header + 2 rows

    def test_table_empty(self):
        block = table_block([], [])
        assert block["type"] == "paragraph"  # degrades gracefully

    def test_image(self):
        block = image_block("https://example.com/img.png", caption="logo")
        assert block["type"] == "image"
        assert block["image"]["external"]["url"] == "https://example.com/img.png"


class TestMetadataCallout:
    def test_basic(self):
        block = metadata_callout(
            source_path="01 Daily/2026-02-16.md",
            last_synced="2026-02-16T12:00:00Z",
            content_hash="abc123def456",
        )
        assert block["type"] == "callout"
        text = block["callout"]["rich_text"][0]["text"]["content"]
        assert "01 Daily/2026-02-16.md" in text

    def test_with_tags(self):
        block = metadata_callout(
            source_path="note.md",
            last_synced="now",
            content_hash="xyz",
            tags=["work", "meeting"],
        )
        text = block["callout"]["rich_text"][0]["text"]["content"]
        assert "work, meeting" in text


class TestChunkBlocks:
    def test_small_list(self):
        blocks = [divider_block() for _ in range(5)]
        chunks = chunk_blocks(blocks, size=100)
        assert len(chunks) == 1
        assert len(chunks[0]) == 5

    def test_exact_boundary(self):
        blocks = [divider_block() for _ in range(100)]
        chunks = chunk_blocks(blocks, size=100)
        assert len(chunks) == 1

    def test_overflow(self):
        blocks = [divider_block() for _ in range(250)]
        chunks = chunk_blocks(blocks, size=100)
        assert len(chunks) == 3
        assert len(chunks[0]) == 100
        assert len(chunks[1]) == 100
        assert len(chunks[2]) == 50
