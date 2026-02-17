"""Notion API wrapper with retry/backoff and page lifecycle methods.

Uses the official ``notion-client`` SDK in synchronous mode.

Key Notion API quirks handled here:
  - Max 100 blocks per append request (we chunk automatically).
  - Page updates require deleting all existing blocks then re-appending.
  - No "move page" endpoint; renames across parents require archive + recreate.
  - Rate limit: ~3 req/s average; 429 responses include Retry-After header.
  - Block nesting limited to 2 levels per single request.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from notion_client import Client as NotionClient
from notion_client.errors import APIResponseError
from tenacity import (
    retry,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential_jitter,
)

from obsidian_notion_sync.notion_blocks import (
    NOTE_TYPE_ICONS,
    chunk_blocks,
)

logger = logging.getLogger(__name__)


def _is_retryable(exc: BaseException) -> bool:
    """Return True for Notion errors that should be retried."""
    if isinstance(exc, APIResponseError):
        return exc.status in (429, 500, 502, 503, 504)
    return False


# Shared retry decorator: exponential backoff 1-30s, jitter, max 6 attempts
_retry_decorator = retry(
    retry=retry_if_exception(_is_retryable),
    wait=wait_exponential_jitter(initial=1, max=30, jitter=2),
    stop=stop_after_attempt(6),
    before_sleep=lambda rs: logger.warning(
        "Retrying Notion API call (attempt %d) after %s",
        rs.attempt_number,
        rs.outcome.exception() if rs.outcome else "unknown",
    ),
    reraise=True,
)


class NotionAPI:
    """High-level wrapper around the Notion SDK with automatic retries."""

    def __init__(self, token: str, dry_run: bool = False) -> None:
        self._client = NotionClient(auth=token, log_level=logging.WARNING)
        self._dry_run = dry_run
        # Simple rate limiter: track last request time
        self._last_request_time: float = 0.0
        self._min_interval: float = 0.35  # ~3 req/s

    def _throttle(self) -> None:
        """Ensure at least _min_interval seconds between requests."""
        now = time.monotonic()
        elapsed = now - self._last_request_time
        if elapsed < self._min_interval:
            time.sleep(self._min_interval - elapsed)
        self._last_request_time = time.monotonic()

    # ------------------------------------------------------------------
    # Work page discovery / creation
    # ------------------------------------------------------------------

    @_retry_decorator
    def find_or_create_work_page(
        self, root_page_id: str, title: str = "Work"
    ) -> str:
        """Find the 'Work' page under root_page_id, or create it.

        Returns the page ID of the Work page.
        """
        self._throttle()
        # List children of the root page
        children = self._get_all_child_pages(root_page_id)
        for child in children:
            child_title = self._extract_page_title(child)
            if child_title and child_title.strip().lower() == title.lower():
                logger.info("Found existing '%s' page: %s", title, child["id"])
                return child["id"]

        # Not found -- create it
        if self._dry_run:
            logger.info("[DRY RUN] Would create '%s' under %s", title, root_page_id)
            return "dry-run-work-page-id"

        logger.info("Creating '%s' page under %s", title, root_page_id)
        self._throttle()
        page = self._client.pages.create(
            parent={"page_id": root_page_id},
            properties={"title": [{"text": {"content": title}}]},
            icon={"type": "emoji", "emoji": "💼"},
        )
        return page["id"]

    @_retry_decorator
    def find_or_create_folder_page(
        self, parent_page_id: str, folder_name: str
    ) -> str:
        """Find or create a folder page under the given parent.

        Returns the page ID.
        """
        self._throttle()
        children = self._get_all_child_pages(parent_page_id)
        for child in children:
            child_title = self._extract_page_title(child)
            if child_title and child_title.strip() == folder_name:
                return child["id"]

        if self._dry_run:
            logger.info("[DRY RUN] Would create folder '%s' under %s", folder_name, parent_page_id)
            return f"dry-run-folder-{folder_name}"

        logger.info("Creating folder page '%s'", folder_name)
        self._throttle()
        page = self._client.pages.create(
            parent={"page_id": parent_page_id},
            properties={"title": [{"text": {"content": folder_name}}]},
            icon={"type": "emoji", "emoji": "📂"},
        )
        return page["id"]

    # ------------------------------------------------------------------
    # Page CRUD
    # ------------------------------------------------------------------

    @_retry_decorator
    def create_page(
        self,
        parent_page_id: str,
        title: str,
        blocks: list[dict[str, Any]],
        icon: str | None = None,
    ) -> str:
        """Create a new Notion page with content.

        Returns the page ID.

        If blocks exceed 100, the first 100 are included in the create call,
        and the rest are appended in subsequent calls.
        """
        if self._dry_run:
            logger.info("[DRY RUN] Would create page '%s' (%d blocks)", title, len(blocks))
            return f"dry-run-page-{title}"

        chunks = chunk_blocks(blocks)
        first_chunk = chunks[0] if chunks else []

        self._throttle()
        page = self._client.pages.create(
            parent={"page_id": parent_page_id},
            properties={"title": [{"text": {"content": title}}]},
            children=first_chunk,
            **({"icon": {"type": "emoji", "emoji": icon}} if icon else {}),
        )
        page_id = page["id"]

        # Append remaining chunks
        for chunk in chunks[1:]:
            self._append_blocks(page_id, chunk)

        return page_id

    @_retry_decorator
    def update_page_content(
        self,
        page_id: str,
        title: str,
        blocks: list[dict[str, Any]],
        icon: str | None = None,
    ) -> None:
        """Update a page's content by replacing all blocks.

        Notion has no patch/diff API for blocks, so we:
          1. Update the page title and icon.
          2. Delete all existing child blocks.
          3. Append the new blocks.
        """
        if self._dry_run:
            logger.info("[DRY RUN] Would update page %s '%s' (%d blocks)", page_id, title, len(blocks))
            return

        # Update title and icon
        props: dict[str, Any] = {"title": [{"text": {"content": title}}]}
        self._throttle()
        update_kwargs: dict[str, Any] = {"page_id": page_id, "properties": props}
        if icon:
            update_kwargs["icon"] = {"type": "emoji", "emoji": icon}
        self._client.pages.update(**update_kwargs)

        # Delete all existing blocks
        self._delete_all_blocks(page_id)

        # Append new content
        for chunk in chunk_blocks(blocks):
            self._append_blocks(page_id, chunk)

    @_retry_decorator
    def archive_page(self, page_id: str) -> None:
        """Archive (soft-delete) a Notion page."""
        if self._dry_run:
            logger.info("[DRY RUN] Would archive page %s", page_id)
            return
        self._throttle()
        self._client.pages.update(page_id=page_id, archived=True)
        logger.info("Archived page %s", page_id)

    # ------------------------------------------------------------------
    # Connectivity check
    # ------------------------------------------------------------------

    def check_connection(self) -> dict[str, Any]:
        """Test the API token by fetching the bot user. Returns user info."""
        self._throttle()
        return self._client.users.me()

    def get_page(self, page_id: str) -> dict[str, Any]:
        """Retrieve a page object."""
        self._throttle()
        return self._client.pages.retrieve(page_id=page_id)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _get_all_child_pages(self, page_id: str) -> list[dict[str, Any]]:
        """Fetch all child blocks of a page that are themselves child_page blocks.

        Paginates automatically.
        """
        if self._dry_run and page_id.startswith("dry-run-"):
            return []

        pages: list[dict[str, Any]] = []
        cursor: str | None = None

        while True:
            self._throttle()
            kwargs: dict[str, Any] = {"block_id": page_id, "page_size": 100}
            if cursor:
                kwargs["start_cursor"] = cursor
            resp = self._client.blocks.children.list(**kwargs)

            for block in resp["results"]:
                if block["type"] == "child_page":
                    pages.append(block)

            if resp.get("has_more"):
                cursor = resp["next_cursor"]
            else:
                break

        return pages

    @staticmethod
    def _extract_page_title(block: dict[str, Any]) -> str | None:
        """Extract the title from a child_page block."""
        cp = block.get("child_page", {})
        return cp.get("title")

    @_retry_decorator
    def _append_blocks(self, page_id: str, blocks: list[dict[str, Any]]) -> None:
        """Append a chunk of blocks to a page."""
        if not blocks:
            return
        self._throttle()
        self._client.blocks.children.append(block_id=page_id, children=blocks)

    @_retry_decorator
    def _delete_all_blocks(self, page_id: str) -> None:
        """Delete all child blocks of a page (for full-content replacement)."""
        cursor: str | None = None
        block_ids: list[str] = []

        # First collect all block IDs
        while True:
            self._throttle()
            kwargs: dict[str, Any] = {"block_id": page_id, "page_size": 100}
            if cursor:
                kwargs["start_cursor"] = cursor
            resp = self._client.blocks.children.list(**kwargs)
            for block in resp["results"]:
                block_ids.append(block["id"])
            if resp.get("has_more"):
                cursor = resp["next_cursor"]
            else:
                break

        # Then delete each one
        for bid in block_ids:
            self._throttle()
            try:
                self._client.blocks.delete(block_id=bid)
            except APIResponseError as exc:
                # Block may already be deleted or not found
                if exc.status == 404:
                    continue
                raise
