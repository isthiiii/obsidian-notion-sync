"""Vault scanning: discover markdown files, compute hashes, detect renames."""

from __future__ import annotations

import hashlib
import logging
import os
from fnmatch import fnmatch
from pathlib import Path

import frontmatter

from obsidian_notion_sync.models import FrontmatterData, VaultFile

logger = logging.getLogger(__name__)


def _normalise_content(text: str) -> str:
    """Strip trailing whitespace from each line for stable hashing."""
    return "\n".join(line.rstrip() for line in text.splitlines())


def compute_hash(content: str) -> str:
    """SHA-256 hex digest of normalised content."""
    normalised = _normalise_content(content)
    return hashlib.sha256(normalised.encode("utf-8", errors="replace")).hexdigest()


def _matches_any_glob(relative: str, patterns: list[str]) -> bool:
    """Check if a relative path matches any of the given glob patterns."""
    for pattern in patterns:
        if fnmatch(relative, pattern):
            return True
        # Also check each path component (for directory-level patterns like ".obsidian/**")
        parts = relative.split("/")
        for i in range(len(parts)):
            prefix = "/".join(parts[: i + 1])
            if fnmatch(prefix, pattern.rstrip("/*").rstrip("/**")):
                return True
    return False


def _should_include(
    relative: str,
    include_globs: list[str],
    exclude_globs: list[str],
) -> bool:
    """Decide whether a file should be included in sync."""
    # If include globs are specified, file must match at least one
    if include_globs:
        if not _matches_any_glob(relative, include_globs):
            return False

    # Exclude globs take precedence
    if _matches_any_glob(relative, exclude_globs):
        return False

    return True


def scan_vault(
    vault_path: Path,
    include_globs: list[str] | None = None,
    exclude_globs: list[str] | None = None,
) -> list[VaultFile]:
    """Walk the vault and return all eligible markdown files.

    Parameters
    ----------
    vault_path:
        Absolute path to the Obsidian vault root.
    include_globs:
        If non-empty, only files matching at least one pattern are considered.
    exclude_globs:
        Files matching any of these patterns are skipped.
    """
    include = include_globs or []
    exclude = exclude_globs or []
    files: list[VaultFile] = []

    for dirpath, dirnames, filenames in os.walk(vault_path):
        # Skip hidden dirs early to avoid descending into them
        dirnames[:] = [d for d in dirnames if not d.startswith(".") or d == ".notion-sync"]

        for fname in sorted(filenames):
            if not fname.endswith(".md"):
                continue

            full = Path(dirpath) / fname
            relative = str(full.relative_to(vault_path)).replace("\\", "/")

            if not _should_include(relative, include, exclude):
                logger.debug("Excluding %s", relative)
                continue

            try:
                raw_text = full.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                logger.warning("Cannot read %s: %s", full, exc)
                continue

            # Parse frontmatter
            try:
                post = frontmatter.loads(raw_text)
                fm = FrontmatterData.from_raw(dict(post.metadata))
                body = post.content
            except Exception:
                logger.debug("No valid frontmatter in %s, using raw content", relative)
                fm = FrontmatterData()
                body = raw_text

            content_hash = compute_hash(raw_text)

            # Get inode for rename detection
            try:
                stat = full.stat()
                inode = stat.st_ino
            except OSError:
                inode = 0

            files.append(
                VaultFile(
                    absolute_path=full,
                    relative_path=relative,
                    content=raw_text,
                    frontmatter=fm,
                    content_hash=content_hash,
                    inode=inode,
                )
            )

    logger.info("Scanned vault: %d markdown files found", len(files))
    return files


def get_folder_hierarchy(files: list[VaultFile]) -> list[str]:
    """Extract the unique set of folder paths that need Notion pages.

    Returns them sorted so parents come before children.
    Example: ["01 Daily", "02 Meetings", "02 Meetings/2026-02"]
    """
    folders: set[str] = set()
    for f in files:
        parts = f.relative_path.split("/")
        # All directory components except the filename
        for i in range(1, len(parts)):
            folders.add("/".join(parts[:i]))
    return sorted(folders)


def detect_renames(
    current_files: list[VaultFile],
    known_paths: set[str],
    find_by_inode,
    find_by_hash,
) -> dict[str, str]:
    """Detect files that were renamed/moved.

    Returns a mapping of old_relative_path -> new_relative_path.

    Strategy:
      1. Identify new files (not in known_paths).
      2. For each, check if a now-missing file had the same inode.
      3. Failing that, check if a now-missing file had the same content hash.
    """
    current_path_set = {f.relative_path for f in current_files}
    missing = known_paths - current_path_set
    new_files = [f for f in current_files if f.relative_path not in known_paths]

    renames: dict[str, str] = {}

    for new_file in new_files:
        # Try inode match first
        if new_file.inode:
            old_rec = find_by_inode(new_file.inode)
            if old_rec and old_rec.relative_path in missing:
                renames[old_rec.relative_path] = new_file.relative_path
                missing.discard(old_rec.relative_path)
                continue

        # Fall back to hash match
        old_rec = find_by_hash(new_file.content_hash)
        if old_rec and old_rec.relative_path in missing:
            renames[old_rec.relative_path] = new_file.relative_path
            missing.discard(old_rec.relative_path)

    if renames:
        logger.info("Detected %d rename(s): %s", len(renames), renames)
    return renames
