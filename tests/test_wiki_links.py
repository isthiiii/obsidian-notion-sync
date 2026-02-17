"""Tests for wiki_links.py -- link resolution logic."""

import tempfile
from pathlib import Path

import pytest

from obsidian_notion_sync.models import SyncRecord
from obsidian_notion_sync.state import StateDB
from obsidian_notion_sync.wiki_links import WikiLinkResolver


@pytest.fixture
def db():
    """Create a temporary state DB with sample records."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "state.sqlite"
        state = StateDB(db_path)

        # Insert sample records
        state.upsert_file(SyncRecord(
            relative_path="01 Daily/2026-02-16.md",
            notion_page_id="page-daily-0216",
            content_hash="aaa",
            last_synced="2026-02-16T00:00:00Z",
            inode=100,
            parent_path="01 Daily",
        ))
        state.upsert_file(SyncRecord(
            relative_path="02 Meetings/2026-02/16-02-2026 - Team Sync.md",
            notion_page_id="page-meeting-team",
            content_hash="bbb",
            last_synced="2026-02-16T00:00:00Z",
            inode=101,
            parent_path="02 Meetings/2026-02",
        ))
        state.upsert_file(SyncRecord(
            relative_path="Security/Audit Plan.md",
            notion_page_id="page-security-audit",
            content_hash="ccc",
            last_synced="2026-02-16T00:00:00Z",
            inode=102,
            parent_path="Security",
        ))

        yield state
        state.close()


class TestWikiLinkResolver:
    def test_resolve_by_name(self, db):
        resolver = WikiLinkResolver(db)
        assert resolver.resolve("2026-02-16") == "page-daily-0216"

    def test_resolve_by_name_case_insensitive(self, db):
        resolver = WikiLinkResolver(db)
        assert resolver.resolve("audit plan") == "page-security-audit"

    def test_resolve_with_heading_anchor(self, db):
        resolver = WikiLinkResolver(db)
        assert resolver.resolve("2026-02-16#Section") == "page-daily-0216"

    def test_resolve_unmatched(self, db):
        resolver = WikiLinkResolver(db)
        assert resolver.resolve("Nonexistent Note") is None

    def test_resolve_full_path(self, db):
        resolver = WikiLinkResolver(db)
        result = resolver.resolve("Security/Audit Plan")
        assert result == "page-security-audit"

    def test_resolver_fn(self, db):
        resolver = WikiLinkResolver(db)
        fn = resolver.make_resolver_fn()
        assert fn("2026-02-16") == "page-daily-0216"
        assert fn("missing") is None

    def test_cache(self, db):
        resolver = WikiLinkResolver(db)
        # First call populates cache
        result1 = resolver.resolve("2026-02-16")
        result2 = resolver.resolve("2026-02-16")
        assert result1 == result2

    def test_refresh(self, db):
        resolver = WikiLinkResolver(db)
        assert resolver.resolve("New Note") is None

        # Add a new record
        db.upsert_file(SyncRecord(
            relative_path="New Note.md",
            notion_page_id="page-new",
            content_hash="ddd",
            last_synced="2026-02-16T00:00:00Z",
            inode=103,
            parent_path="",
        ))
        resolver.refresh()
        assert resolver.resolve("New Note") == "page-new"
