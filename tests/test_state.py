"""Tests for state.py -- SQLite state management."""

import tempfile
from pathlib import Path

import pytest

from obsidian_notion_sync.models import FolderRecord, SyncRecord
from obsidian_notion_sync.state import StateDB


@pytest.fixture
def db():
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "test.sqlite"
        state = StateDB(db_path)
        yield state
        state.close()


class TestSyncState:
    def test_upsert_and_get(self, db):
        rec = SyncRecord(
            relative_path="notes/test.md",
            notion_page_id="page-123",
            content_hash="abc",
            last_synced="2026-01-01T00:00:00Z",
            inode=42,
            parent_path="notes",
        )
        db.upsert_file(rec)
        fetched = db.get_file("notes/test.md")
        assert fetched is not None
        assert fetched.notion_page_id == "page-123"
        assert fetched.inode == 42

    def test_upsert_overwrites(self, db):
        rec1 = SyncRecord(
            relative_path="test.md",
            notion_page_id="page-1",
            content_hash="hash1",
            last_synced="2026-01-01",
            parent_path="",
        )
        db.upsert_file(rec1)

        rec2 = SyncRecord(
            relative_path="test.md",
            notion_page_id="page-2",
            content_hash="hash2",
            last_synced="2026-01-02",
            parent_path="",
        )
        db.upsert_file(rec2)

        fetched = db.get_file("test.md")
        assert fetched.notion_page_id == "page-2"
        assert fetched.content_hash == "hash2"

    def test_delete(self, db):
        rec = SyncRecord(
            relative_path="delete_me.md",
            notion_page_id="p",
            content_hash="h",
            last_synced="now",
            parent_path="",
        )
        db.upsert_file(rec)
        db.delete_file("delete_me.md")
        assert db.get_file("delete_me.md") is None

    def test_get_all(self, db):
        for i in range(3):
            db.upsert_file(SyncRecord(
                relative_path=f"file{i}.md",
                notion_page_id=f"p{i}",
                content_hash=f"h{i}",
                last_synced="now",
                parent_path="",
            ))
        assert len(db.get_all_files()) == 3

    def test_find_by_inode(self, db):
        db.upsert_file(SyncRecord(
            relative_path="a.md",
            notion_page_id="pa",
            content_hash="ha",
            last_synced="now",
            inode=12345,
            parent_path="",
        ))
        found = db.find_by_inode(12345)
        assert found is not None
        assert found.relative_path == "a.md"
        assert db.find_by_inode(0) is None
        assert db.find_by_inode(99999) is None

    def test_find_by_hash(self, db):
        db.upsert_file(SyncRecord(
            relative_path="b.md",
            notion_page_id="pb",
            content_hash="unique_hash",
            last_synced="now",
            parent_path="",
        ))
        found = db.find_by_hash("unique_hash")
        assert found is not None
        assert found.relative_path == "b.md"
        assert db.find_by_hash("nonexistent") is None

    def test_file_count(self, db):
        assert db.file_count() == 0
        db.upsert_file(SyncRecord(
            relative_path="x.md",
            notion_page_id="px",
            content_hash="hx",
            last_synced="now",
            parent_path="",
        ))
        assert db.file_count() == 1


class TestFolderPages:
    def test_upsert_and_get(self, db):
        rec = FolderRecord(relative_folder="02 Meetings/2026-02", notion_page_id="folder-123")
        db.upsert_folder(rec)
        fetched = db.get_folder("02 Meetings/2026-02")
        assert fetched is not None
        assert fetched.notion_page_id == "folder-123"

    def test_get_all(self, db):
        db.upsert_folder(FolderRecord(relative_folder="a", notion_page_id="fa"))
        db.upsert_folder(FolderRecord(relative_folder="b", notion_page_id="fb"))
        assert len(db.get_all_folders()) == 2


class TestMeta:
    def test_set_and_get(self, db):
        db.set_meta("key1", "value1")
        assert db.get_meta("key1") == "value1"
        assert db.get_meta("missing") is None

    def test_last_sync_time(self, db):
        assert db.get_last_sync_time() is None
        db.set_last_sync_time()
        assert db.get_last_sync_time() is not None


class TestNoteNameLookup:
    def test_get_page_id_by_note_name(self, db):
        db.upsert_file(SyncRecord(
            relative_path="01 Daily/2026-02-16.md",
            notion_page_id="page-daily",
            content_hash="h",
            last_synced="now",
            parent_path="01 Daily",
        ))
        assert db.get_page_id_by_note_name("2026-02-16") == "page-daily"
        assert db.get_page_id_by_note_name("nonexistent") is None

    def test_case_insensitive(self, db):
        db.upsert_file(SyncRecord(
            relative_path="Security/Audit Plan.md",
            notion_page_id="page-audit",
            content_hash="h",
            last_synced="now",
            parent_path="Security",
        ))
        assert db.get_page_id_by_note_name("audit plan") == "page-audit"
