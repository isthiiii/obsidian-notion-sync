"""Application configuration loaded from env vars, .env file, and CLI overrides."""

from __future__ import annotations

import logging
from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings

logger = logging.getLogger(__name__)

DEFAULT_EXCLUDES: list[str] = [
    ".obsidian/**",
    ".git/**",
    ".notion-sync/**",
    "99 Templates/**",
]


class SyncSettings(BaseSettings):
    """All configuration for the sync tool.

    Values are loaded (lowest-to-highest priority):
      1. Field defaults
      2. .env file
      3. Environment variables
      4. Explicit overrides via CLI (applied after construction)
    """

    vault_path: Path = Field(
        default=Path("."),
        description="Path to the Obsidian vault root directory.",
    )
    notion_token: SecretStr = Field(
        ...,
        description="Notion integration token (env: NOTION_TOKEN).",
    )
    work_page_id: str | None = Field(
        default=None,
        description="Notion page ID for the top-level 'Work' page.",
    )
    root_page_id: str | None = Field(
        default=None,
        description="Notion page ID under which 'Work' will be found or created.",
    )
    exclude_globs: list[str] = Field(
        default_factory=lambda: list(DEFAULT_EXCLUDES),
        description="Glob patterns to exclude from sync.",
    )
    include_globs: list[str] = Field(
        default_factory=list,
        description="Glob patterns to include (overrides excludes when non-empty).",
    )
    dry_run: bool = Field(
        default=False,
        description="If True, compute what would happen but make no Notion API calls.",
    )
    verbose: bool = Field(
        default=False,
        description="Enable debug-level logging.",
    )
    max_workers: int = Field(
        default=4,
        ge=1,
        le=20,
        description="Max thread-pool workers for vault scanning.",
    )

    model_config = {
        "env_prefix": "",
        "env_file": ".env",
        "env_file_encoding": "utf-8",
        "extra": "ignore",
        "env_nested_delimiter": "__",
        "case_sensitive": False,
    }

    @field_validator("vault_path", mode="after")
    @classmethod
    def _resolve_vault_path(cls, v: Path) -> Path:
        return v.expanduser().resolve()

    @property
    def state_dir(self) -> Path:
        """Directory for the local sync state database."""
        return self.vault_path / ".notion-sync"

    @property
    def state_db_path(self) -> Path:
        return self.state_dir / "state.sqlite"

    def ensure_state_dir(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)

    def validate_page_ids(self) -> None:
        """Ensure at least one page ID is configured."""
        if not self.work_page_id and not self.root_page_id:
            raise ValueError(
                "Either WORK_PAGE_ID or ROOT_PAGE_ID must be set. "
                "See README.md for how to obtain Notion page IDs."
            )
