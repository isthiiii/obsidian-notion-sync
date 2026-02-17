"""Sync engine: orchestrates the five-phase Obsidian -> Notion sync.

Phases:
  1. Scan   – discover vault files, compute hashes
  2. Hierarchy – ensure Notion folder-page structure exists
  3. Sync   – create/update/skip individual file pages
  4. Deletions – archive Notion pages for locally deleted files
  5. Wiki-link post-pass – re-render pages with newly resolved links
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from obsidian_notion_sync.config import SyncSettings
from obsidian_notion_sync.markdown_parser import parse_markdown_file
from obsidian_notion_sync.models import (
    FolderRecord,
    FrontmatterData,
    SyncAction,
    SyncRecord,
    SyncResult,
    VaultFile,
)
from obsidian_notion_sync.notion_api import NotionAPI
from obsidian_notion_sync.notion_blocks import (
    NOTE_TYPE_ICONS,
    metadata_callout,
)
from obsidian_notion_sync.state import StateDB
from obsidian_notion_sync.vault import (
    detect_renames,
    get_folder_hierarchy,
    scan_vault,
)
from obsidian_notion_sync.wiki_links import WikiLinkResolver

logger = logging.getLogger(__name__)


class SyncEngine:
    """Main orchestrator for Obsidian → Notion sync."""

    def __init__(self, settings: SyncSettings) -> None:
        self._settings = settings
        settings.ensure_state_dir()
        self._db = StateDB(settings.state_db_path)
        self._api = NotionAPI(
            token=settings.notion_token.get_secret_value(),
            dry_run=settings.dry_run,
        )
        self._resolver = WikiLinkResolver(self._db)
        self._result = SyncResult()
        self._work_page_id: str = ""

    def close(self) -> None:
        self._db.close()

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    def run(self) -> SyncResult:
        """Execute the full sync pipeline. Returns a result summary."""
        try:
            self._ensure_work_page()
            files = self._phase_scan()
            self._phase_hierarchy(files)
            self._phase_sync(files)
            self._phase_deletions(files)
            self._phase_wiki_post_pass(files)
            if not self._settings.dry_run:
                self._db.set_last_sync_time()
        except Exception as exc:
            logger.exception("Sync failed with an unhandled error")
            self._result.errors += 1
            self._result.error_details.append(f"Fatal: {exc}")
        return self._result

    # ------------------------------------------------------------------
    # Phase 0: Resolve Work page
    # ------------------------------------------------------------------

    def _ensure_work_page(self) -> None:
        """Find or create the top-level 'Work' page in Notion."""
        if self._settings.work_page_id:
            self._work_page_id = self._settings.work_page_id
            logger.info("Using configured Work page ID: %s", self._work_page_id)
            return

        if not self._settings.root_page_id:
            raise ValueError(
                "Either work_page_id or root_page_id must be set. "
                "See README for how to obtain page IDs."
            )

        self._work_page_id = self._api.find_or_create_work_page(
            self._settings.root_page_id
        )
        logger.info("Work page ID: %s", self._work_page_id)

    # ------------------------------------------------------------------
    # Phase 1: Scan vault
    # ------------------------------------------------------------------

    def _phase_scan(self) -> list[VaultFile]:
        logger.info("Phase 1: Scanning vault at %s", self._settings.vault_path)
        files = scan_vault(
            self._settings.vault_path,
            include_globs=self._settings.include_globs or None,
            exclude_globs=self._settings.exclude_globs or None,
        )
        logger.info("Found %d files to process", len(files))
        return files

    # ------------------------------------------------------------------
    # Phase 2: Ensure folder hierarchy
    # ------------------------------------------------------------------

    def _phase_hierarchy(self, files: list[VaultFile]) -> None:
        logger.info("Phase 2: Ensuring Notion folder hierarchy")
        folders = get_folder_hierarchy(files)
        for folder_path in folders:
            self._ensure_folder(folder_path)

    def _ensure_folder(self, folder_path: str) -> str:
        """Ensure a folder page exists in Notion, returning its page ID.

        Works top-down: for "02 Meetings/2026-02", first ensures "02 Meetings"
        exists under Work, then "2026-02" under that.
        """
        # Check cache first
        existing = self._db.get_folder(folder_path)
        if existing:
            return existing.notion_page_id

        parts = folder_path.split("/")
        parent_id = self._work_page_id

        # Ensure each level exists
        for i, part in enumerate(parts):
            partial = "/".join(parts[: i + 1])
            cached = self._db.get_folder(partial)
            if cached:
                parent_id = cached.notion_page_id
                continue

            page_id = self._api.find_or_create_folder_page(parent_id, part)
            if not self._settings.dry_run:
                self._db.upsert_folder(FolderRecord(
                    relative_folder=partial,
                    notion_page_id=page_id,
                ))
            parent_id = page_id

        return parent_id

    # ------------------------------------------------------------------
    # Phase 3: Sync files
    # ------------------------------------------------------------------

    def _phase_sync(self, files: list[VaultFile]) -> None:
        logger.info("Phase 3: Syncing %d files", len(files))

        # Detect renames before processing
        known_paths = {r.relative_path for r in self._db.get_all_files()}
        renames = detect_renames(
            files, known_paths,
            find_by_inode=self._db.find_by_inode,
            find_by_hash=self._db.find_by_hash,
        )

        for vf in files:
            try:
                old_path = None
                for op, np in renames.items():
                    if np == vf.relative_path:
                        old_path = op
                        break

                if old_path:
                    self._handle_rename(vf, old_path)
                else:
                    self._sync_file(vf)
            except Exception as exc:
                logger.error("Error syncing %s: %s", vf.relative_path, exc, exc_info=True)
                self._result.errors += 1
                self._result.error_details.append(f"{vf.relative_path}: {exc}")

    def _sync_file(self, vf: VaultFile) -> None:
        """Sync a single file: create, update, or skip."""
        existing = self._db.get_file(vf.relative_path)

        if existing and existing.content_hash == vf.content_hash:
            logger.debug("Skipping unchanged: %s", vf.relative_path)
            self._result.skipped += 1
            return

        # Parse markdown into blocks
        now = datetime.now(timezone.utc).isoformat()
        blocks = self._build_page_blocks(vf, now)
        title = self._get_title(vf)
        icon = NOTE_TYPE_ICONS.get(vf.frontmatter.type or "", None)

        # Determine parent folder
        parent_folder = self._get_parent_folder(vf.relative_path)
        parent_id = self._work_page_id
        if parent_folder:
            folder_rec = self._db.get_folder(parent_folder)
            if folder_rec:
                parent_id = folder_rec.notion_page_id

        if existing:
            # Update existing page
            logger.info("Updating: %s", vf.relative_path)
            self._api.update_page_content(
                existing.notion_page_id, title, blocks, icon=icon,
            )
            if not self._settings.dry_run:
                self._db.upsert_file(SyncRecord(
                    relative_path=vf.relative_path,
                    notion_page_id=existing.notion_page_id,
                    content_hash=vf.content_hash,
                    last_synced=now,
                    inode=vf.inode,
                    parent_path=parent_folder,
                ))
            self._result.updated += 1
        else:
            # Create new page
            logger.info("Creating: %s", vf.relative_path)
            page_id = self._api.create_page(parent_id, title, blocks, icon=icon)
            if not self._settings.dry_run:
                self._db.upsert_file(SyncRecord(
                    relative_path=vf.relative_path,
                    notion_page_id=page_id,
                    content_hash=vf.content_hash,
                    last_synced=now,
                    inode=vf.inode,
                    parent_path=parent_folder,
                ))
            self._result.created += 1

    def _handle_rename(self, vf: VaultFile, old_path: str) -> None:
        """Handle a file rename/move.

        Notion doesn't support moving a page between parents via API.
        If the parent folder changed, we archive the old page and create a new one.
        If only the filename changed (same parent), we update title and metadata.
        """
        old_rec = self._db.get_file(old_path)
        if not old_rec:
            # Treat as new file
            self._sync_file(vf)
            return

        old_parent = self._get_parent_folder(old_path)
        new_parent = self._get_parent_folder(vf.relative_path)

        now = datetime.now(timezone.utc).isoformat()

        if old_parent == new_parent:
            # Same parent: just update title and content
            logger.info("Rename (same folder): %s -> %s", old_path, vf.relative_path)
            blocks = self._build_page_blocks(vf, now)
            title = self._get_title(vf)
            icon = NOTE_TYPE_ICONS.get(vf.frontmatter.type or "", None)
            self._api.update_page_content(old_rec.notion_page_id, title, blocks, icon=icon)

            # Update DB: delete old, insert new
            if not self._settings.dry_run:
                self._db.delete_file(old_path)
                self._db.upsert_file(SyncRecord(
                    relative_path=vf.relative_path,
                    notion_page_id=old_rec.notion_page_id,
                    content_hash=vf.content_hash,
                    last_synced=now,
                    inode=vf.inode,
                    parent_path=new_parent,
                ))
        else:
            # Different parent: archive old, create new
            logger.info("Move: %s -> %s (archive + recreate)", old_path, vf.relative_path)
            self._api.archive_page(old_rec.notion_page_id)
            if not self._settings.dry_run:
                self._db.delete_file(old_path)

            # Create in new location
            self._sync_file(vf)

        self._result.renamed += 1

    # ------------------------------------------------------------------
    # Phase 4: Handle deletions
    # ------------------------------------------------------------------

    def _phase_deletions(self, files: list[VaultFile]) -> None:
        logger.info("Phase 4: Checking for deleted files")
        current_paths = {f.relative_path for f in files}
        all_records = self._db.get_all_files()

        for rec in all_records:
            if rec.relative_path not in current_paths:
                logger.info("Archiving deleted: %s", rec.relative_path)
                try:
                    self._api.archive_page(rec.notion_page_id)
                    if not self._settings.dry_run:
                        self._db.delete_file(rec.relative_path)
                    self._result.archived += 1
                except Exception as exc:
                    logger.error("Error archiving %s: %s", rec.relative_path, exc)
                    self._result.errors += 1
                    self._result.error_details.append(f"Archive {rec.relative_path}: {exc}")

    # ------------------------------------------------------------------
    # Phase 5: Wiki-link post-pass
    # ------------------------------------------------------------------

    def _phase_wiki_post_pass(self, files: list[VaultFile]) -> None:
        """Re-render pages that had unresolved wiki links.

        After Phase 3 creates all pages, previously unresolved [[links]]
        may now have targets. We re-parse and update only those pages.
        """
        # Collect files that need wiki-link re-rendering
        candidates = []
        for vf in files:
            rec = self._db.get_file(vf.relative_path)
            if not rec:
                continue
            if "[[" not in vf.content:
                continue
            candidates.append((vf, rec))

        logger.info("Phase 5: Wiki-link resolution post-pass (%d files with wiki links)", len(candidates))
        if not candidates:
            return

        self._resolver.refresh()
        last_sync = self._db.get_last_sync_time()
        updated = 0

        for i, (vf, rec) in enumerate(candidates, 1):
            # Only update if the page was just created in this run
            # (to avoid redundant updates for pages that were already up-to-date)
            if rec.last_synced == last_sync:
                continue

            # Re-parse with updated resolver
            now = datetime.now(timezone.utc).isoformat()
            blocks = self._build_page_blocks(vf, now)
            title = self._get_title(vf)
            icon = NOTE_TYPE_ICONS.get(vf.frontmatter.type or "", None)

            try:
                logger.info("Post-pass [%d/%d]: updating %s", i, len(candidates), vf.relative_path)
                self._api.update_page_content(rec.notion_page_id, title, blocks, icon=icon)
                updated += 1
            except Exception as exc:
                logger.warning("Wiki post-pass error for %s: %s", vf.relative_path, exc)

        logger.info("Post-pass complete: %d pages updated", updated)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _build_page_blocks(
        self, vf: VaultFile, now: str,
    ) -> list[dict[str, Any]]:
        """Parse a vault file and prepend the metadata callout."""
        _, content_blocks = parse_markdown_file(
            vf.content,
            wiki_link_resolver=self._resolver.make_resolver_fn(),
        )

        meta_block = metadata_callout(
            source_path=vf.relative_path,
            last_synced=now,
            content_hash=vf.content_hash,
            tags=vf.frontmatter.tags,
            status=vf.frontmatter.status,
            note_type=vf.frontmatter.type,
            date=vf.frontmatter.date,
        )

        return [meta_block] + content_blocks

    @staticmethod
    def _get_title(vf: VaultFile) -> str:
        """Determine the page title: frontmatter title > filename sans extension."""
        if vf.frontmatter.title:
            return vf.frontmatter.title
        basename = vf.relative_path.rsplit("/", 1)[-1]
        return basename.rsplit(".", 1)[0] if "." in basename else basename

    @staticmethod
    def _get_parent_folder(relative_path: str) -> str:
        """Get the parent folder's relative path, or empty string for root-level files."""
        parts = relative_path.rsplit("/", 1)
        return parts[0] if len(parts) > 1 else ""
