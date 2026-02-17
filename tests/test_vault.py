"""Tests for vault.py -- file scanning and rename detection."""

import tempfile
from pathlib import Path

import pytest

from obsidian_notion_sync.models import VaultFile
from obsidian_notion_sync.vault import (
    compute_hash,
    detect_renames,
    get_folder_hierarchy,
    scan_vault,
)


class TestComputeHash:
    def test_stable_hash(self):
        h1 = compute_hash("hello\nworld")
        h2 = compute_hash("hello\nworld")
        assert h1 == h2

    def test_trailing_whitespace_ignored(self):
        h1 = compute_hash("hello  \nworld  ")
        h2 = compute_hash("hello\nworld")
        assert h1 == h2

    def test_different_content(self):
        h1 = compute_hash("abc")
        h2 = compute_hash("xyz")
        assert h1 != h2


class TestScanVault:
    def test_scan_basic(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "note.md").write_text("# Hello\n\nBody")
            (root / "sub").mkdir()
            (root / "sub" / "deep.md").write_text("content")
            (root / "ignore.txt").write_text("not markdown")

            files = scan_vault(root)
            assert len(files) == 2
            paths = {f.relative_path for f in files}
            assert "note.md" in paths
            assert "sub/deep.md" in paths

    def test_scan_with_exclude(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "keep.md").write_text("keep")
            (root / "templates").mkdir()
            (root / "templates" / "skip.md").write_text("skip")

            files = scan_vault(root, exclude_globs=["templates/**"])
            assert len(files) == 1
            assert files[0].relative_path == "keep.md"

    def test_scan_with_frontmatter(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "note.md").write_text(
                "---\ntitle: Test\ntags: [a, b]\n---\n\n# Body"
            )

            files = scan_vault(root)
            assert files[0].frontmatter.title == "Test"
            assert files[0].frontmatter.tags == ["a", "b"]


class TestGetFolderHierarchy:
    def test_basic(self):
        files = [
            VaultFile(
                absolute_path=Path("/v/a/b/c.md"),
                relative_path="a/b/c.md",
                content="",
                frontmatter=_fm(),
                content_hash="x",
            ),
            VaultFile(
                absolute_path=Path("/v/a/d.md"),
                relative_path="a/d.md",
                content="",
                frontmatter=_fm(),
                content_hash="y",
            ),
            VaultFile(
                absolute_path=Path("/v/root.md"),
                relative_path="root.md",
                content="",
                frontmatter=_fm(),
                content_hash="z",
            ),
        ]
        folders = get_folder_hierarchy(files)
        assert folders == ["a", "a/b"]

    def test_empty(self):
        assert get_folder_hierarchy([]) == []


class TestDetectRenames:
    def test_inode_match(self):
        files = [
            VaultFile(
                absolute_path=Path("/v/new_name.md"),
                relative_path="new_name.md",
                content="same content",
                frontmatter=_fm(),
                content_hash="hash1",
                inode=42,
            ),
        ]
        known = {"old_name.md"}

        class FakeRec:
            def __init__(self, path):
                self.relative_path = path

        renames = detect_renames(
            files, known,
            find_by_inode=lambda ino: FakeRec("old_name.md") if ino == 42 else None,
            find_by_hash=lambda h: None,
        )
        assert renames == {"old_name.md": "new_name.md"}

    def test_hash_match_fallback(self):
        files = [
            VaultFile(
                absolute_path=Path("/v/new.md"),
                relative_path="new.md",
                content="content",
                frontmatter=_fm(),
                content_hash="samehash",
                inode=0,
            ),
        ]
        known = {"old.md"}

        class FakeRec:
            def __init__(self, path):
                self.relative_path = path

        renames = detect_renames(
            files, known,
            find_by_inode=lambda ino: None,
            find_by_hash=lambda h: FakeRec("old.md") if h == "samehash" else None,
        )
        assert renames == {"old.md": "new.md"}

    def test_no_rename(self):
        files = [
            VaultFile(
                absolute_path=Path("/v/existing.md"),
                relative_path="existing.md",
                content="",
                frontmatter=_fm(),
                content_hash="h",
            ),
        ]
        known = {"existing.md"}
        renames = detect_renames(files, known, lambda i: None, lambda h: None)
        assert renames == {}


def _fm():
    from obsidian_notion_sync.models import FrontmatterData
    return FrontmatterData()
