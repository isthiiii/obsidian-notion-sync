"""Tests for markdown_parser.py -- MD -> Notion block conversion."""

import pytest

from obsidian_notion_sync.markdown_parser import parse_markdown_body, parse_markdown_file


class TestHeadings:
    def test_h1(self):
        blocks = parse_markdown_body("# Hello")
        assert len(blocks) == 1
        assert blocks[0]["type"] == "heading_1"
        assert blocks[0]["heading_1"]["rich_text"][0]["text"]["content"] == "Hello"

    def test_h2(self):
        blocks = parse_markdown_body("## Sub")
        assert blocks[0]["type"] == "heading_2"

    def test_h3(self):
        blocks = parse_markdown_body("### Deep")
        assert blocks[0]["type"] == "heading_3"

    def test_h4_maps_to_h3(self):
        blocks = parse_markdown_body("#### Very Deep")
        # h4+ should map to heading_3
        assert blocks[0]["type"] == "heading_3"


class TestParagraphs:
    def test_simple(self):
        blocks = parse_markdown_body("Just some text.")
        assert len(blocks) == 1
        assert blocks[0]["type"] == "paragraph"

    def test_bold(self):
        blocks = parse_markdown_body("This is **bold** text.")
        rt = blocks[0]["paragraph"]["rich_text"]
        bold_seg = [s for s in rt if s.get("annotations", {}).get("bold")]
        assert len(bold_seg) >= 1

    def test_italic(self):
        blocks = parse_markdown_body("This is *italic* text.")
        rt = blocks[0]["paragraph"]["rich_text"]
        italic_seg = [s for s in rt if s.get("annotations", {}).get("italic")]
        assert len(italic_seg) >= 1

    def test_inline_code(self):
        blocks = parse_markdown_body("Use `console.log`.")
        rt = blocks[0]["paragraph"]["rich_text"]
        code_seg = [s for s in rt if s.get("annotations", {}).get("code")]
        assert len(code_seg) >= 1


class TestLinks:
    def test_standard_link(self):
        blocks = parse_markdown_body("[Example](https://example.com)")
        rt = blocks[0]["paragraph"]["rich_text"]
        linked = [s for s in rt if s.get("text", {}).get("link")]
        assert len(linked) >= 1
        assert linked[0]["text"]["link"]["url"] == "https://example.com"


class TestLists:
    def test_bullet_list(self):
        md = "- one\n- two\n- three"
        blocks = parse_markdown_body(md)
        assert all(b["type"] == "bulleted_list_item" for b in blocks)
        assert len(blocks) == 3

    def test_numbered_list(self):
        md = "1. first\n2. second"
        blocks = parse_markdown_body(md)
        assert all(b["type"] == "numbered_list_item" for b in blocks)

    def test_task_list(self):
        md = "- [ ] unchecked\n- [x] checked"
        blocks = parse_markdown_body(md)
        assert blocks[0]["type"] == "to_do"
        assert blocks[0]["to_do"]["checked"] is False
        assert blocks[1]["type"] == "to_do"
        assert blocks[1]["to_do"]["checked"] is True


class TestCodeBlocks:
    def test_fenced(self):
        md = "```python\nprint('hi')\n```"
        blocks = parse_markdown_body(md)
        assert blocks[0]["type"] == "code"
        assert blocks[0]["code"]["language"] == "python"
        assert "print" in blocks[0]["code"]["rich_text"][0]["text"]["content"]

    def test_fenced_no_language(self):
        md = "```\nsome code\n```"
        blocks = parse_markdown_body(md)
        assert blocks[0]["type"] == "code"
        assert blocks[0]["code"]["language"] == "plain text"


class TestBlockquotes:
    def test_simple_quote(self):
        md = "> This is a quote"
        blocks = parse_markdown_body(md)
        assert blocks[0]["type"] == "quote"

    def test_callout(self):
        md = "> [!info] Important note\n> Some details here"
        blocks = parse_markdown_body(md)
        assert blocks[0]["type"] == "callout"
        assert blocks[0]["callout"]["icon"]["emoji"] == "ℹ️"

    def test_warning_callout(self):
        md = "> [!warning] Watch out\n> Be careful"
        blocks = parse_markdown_body(md)
        assert blocks[0]["type"] == "callout"
        assert blocks[0]["callout"]["icon"]["emoji"] == "⚠️"


class TestHorizontalRule:
    def test_hr(self):
        md = "Above\n\n---\n\nBelow"
        blocks = parse_markdown_body(md)
        types = [b["type"] for b in blocks]
        assert "divider" in types


class TestTables:
    def test_simple_table(self):
        md = "| Name | Age |\n|------|-----|\n| Alice | 30 |\n| Bob | 25 |"
        blocks = parse_markdown_body(md)
        assert blocks[0]["type"] == "table"
        assert blocks[0]["table"]["table_width"] == 2
        assert len(blocks[0]["table"]["children"]) == 3  # header + 2 rows


class TestWikiLinks:
    def test_unresolved_wiki_link(self):
        md = "See [[My Note]] for details."
        blocks = parse_markdown_body(md)
        rt = blocks[0]["paragraph"]["rich_text"]
        # Unresolved links render as italic text
        texts = "".join(s["text"]["content"] for s in rt if s.get("type") == "text")
        assert "My Note" in texts

    def test_resolved_wiki_link(self):
        resolver = lambda name: "abc-123" if name == "My Note" else None
        md = "See [[My Note]] for details."
        blocks = parse_markdown_body(md, wiki_link_resolver=resolver)
        rt = blocks[0]["paragraph"]["rich_text"]
        linked = [s for s in rt if s.get("text", {}).get("link")]
        assert len(linked) >= 1

    def test_wiki_link_with_alias(self):
        resolver = lambda name: "abc-123" if name == "Long Note Name" else None
        md = "See [[Long Note Name|short]] for details."
        blocks = parse_markdown_body(md, wiki_link_resolver=resolver)
        rt = blocks[0]["paragraph"]["rich_text"]
        texts = "".join(s["text"]["content"] for s in rt if s.get("type") == "text")
        assert "short" in texts

    def test_embed(self):
        md = "Content: ![[Embedded Note]]"
        blocks = parse_markdown_body(md)
        rt = blocks[0]["paragraph"]["rich_text"]
        texts = "".join(s["text"]["content"] for s in rt if s.get("type") == "text")
        assert "Embedded Note" in texts


class TestFrontmatter:
    def test_parse_with_frontmatter(self):
        md = "---\ntitle: My Title\ntags: [work, meeting]\nstatus: draft\ntype: daily\ndate: 2026-02-16\n---\n\n# Content\n\nBody here."
        fm, blocks = parse_markdown_file(md)
        assert fm.title == "My Title"
        assert fm.tags == ["work", "meeting"]
        assert fm.status == "draft"
        assert fm.type == "daily"
        assert fm.date == "2026-02-16"
        assert any(b["type"] == "heading_1" for b in blocks)

    def test_no_frontmatter(self):
        md = "# Just Markdown\n\nNo frontmatter here."
        fm, blocks = parse_markdown_file(md)
        assert fm.title is None
        assert fm.tags == []
        assert len(blocks) >= 1
