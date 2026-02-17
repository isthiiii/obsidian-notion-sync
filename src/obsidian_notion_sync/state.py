"""SQLite-backed sync state persistence.

Tables
------
sync_state   – maps vault relative paths to Notion page IDs + metadata.
folder_pages – maps folder relative paths to their Notion page IDs.
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from obsidian_notion_sync.models import FolderRecord, SyncRecord

logger = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sync_state (
    relative_path  TEXT    PRIMARY KEY,
    notion_page_id TEXT    NOT NULL,
    content_hash   TEXT    NOT NULL,
    last_synced    TEXT    NOT NULL,
    inode          INTEGER NOT NULL DEFAULT 0,
    parent_path    TEXT    NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS folder_pages (
    relative_folder TEXT PRIMARY KEY,
    notion_page_id  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class StateDB:
    """Thin wrapper around a SQLite database for sync state."""

    def __init__(self, db_path: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(db_path), isolation_level="DEFERRED")
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._create_tables()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def _create_tables(self) -> None:
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    # ------------------------------------------------------------------
    # sync_state CRUD
    # ------------------------------------------------------------------

    def upsert_file(self, rec: SyncRecord) -> None:
        self._conn.execute(
            """
            INSERT INTO sync_state (relative_path, notion_page_id, content_hash, last_synced, inode, parent_path)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(relative_path) DO UPDATE SET
                notion_page_id = excluded.notion_page_id,
                content_hash   = excluded.content_hash,
                last_synced    = excluded.last_synced,
                inode          = excluded.inode,
                parent_path    = excluded.parent_path
            """,
            (
                rec.relative_path,
                rec.notion_page_id,
                rec.content_hash,
                rec.last_synced,
                rec.inode,
                rec.parent_path,
            ),
        )
        self._conn.commit()

    def get_file(self, relative_path: str) -> SyncRecord | None:
        row = self._conn.execute(
            "SELECT * FROM sync_state WHERE relative_path = ?",
            (relative_path,),
        ).fetchone()
        if row is None:
            return None
        return SyncRecord(**dict(row))

    def get_all_files(self) -> list[SyncRecord]:
        rows = self._conn.execute("SELECT * FROM sync_state").fetchall()
        return [SyncRecord(**dict(r)) for r in rows]

    def delete_file(self, relative_path: str) -> None:
        self._conn.execute(
            "DELETE FROM sync_state WHERE relative_path = ?",
            (relative_path,),
        )
        self._conn.commit()

    def rename_file(self, old_path: str, new_path: str) -> None:
        """Update the relative_path key (used after rename detection)."""
        self._conn.execute(
            "UPDATE sync_state SET relative_path = ? WHERE relative_path = ?",
            (new_path, old_path),
        )
        self._conn.commit()

    def find_by_inode(self, inode: int) -> SyncRecord | None:
        """Look up a record by inode number (for rename detection)."""
        if inode == 0:
            return None
        row = self._conn.execute(
            "SELECT * FROM sync_state WHERE inode = ? LIMIT 1",
            (inode,),
        ).fetchone()
        if row is None:
            return None
        return SyncRecord(**dict(row))

    def find_by_hash(self, content_hash: str) -> SyncRecord | None:
        """Look up a record by content hash (fallback rename detection)."""
        row = self._conn.execute(
            "SELECT * FROM sync_state WHERE content_hash = ? LIMIT 1",
            (content_hash,),
        ).fetchone()
        if row is None:
            return None
        return SyncRecord(**dict(row))

    # ------------------------------------------------------------------
    # folder_pages CRUD
    # ------------------------------------------------------------------

    def upsert_folder(self, rec: FolderRecord) -> None:
        self._conn.execute(
            """
            INSERT INTO folder_pages (relative_folder, notion_page_id)
            VALUES (?, ?)
            ON CONFLICT(relative_folder) DO UPDATE SET
                notion_page_id = excluded.notion_page_id
            """,
            (rec.relative_folder, rec.notion_page_id),
        )
        self._conn.commit()

    def get_folder(self, relative_folder: str) -> FolderRecord | None:
        row = self._conn.execute(
            "SELECT * FROM folder_pages WHERE relative_folder = ?",
            (relative_folder,),
        ).fetchone()
        if row is None:
            return None
        return FolderRecord(**dict(row))

    def get_all_folders(self) -> list[FolderRecord]:
        rows = self._conn.execute("SELECT * FROM folder_pages").fetchall()
        return [FolderRecord(**dict(r)) for r in rows]

    # ------------------------------------------------------------------
    # Meta
    # ------------------------------------------------------------------

    def set_meta(self, key: str, value: str) -> None:
        self._conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        self._conn.commit()

    def get_meta(self, key: str) -> str | None:
        row = self._conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def set_last_sync_time(self) -> None:
        self.set_meta("last_sync", datetime.now(timezone.utc).isoformat())

    def get_last_sync_time(self) -> str | None:
        return self.get_meta("last_sync")

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------

    def file_count(self) -> int:
        row = self._conn.execute("SELECT COUNT(*) AS c FROM sync_state").fetchone()
        return row["c"]

    def folder_count(self) -> int:
        row = self._conn.execute("SELECT COUNT(*) AS c FROM folder_pages").fetchone()
        return row["c"]

    def get_page_id_by_note_name(self, note_name: str) -> str | None:
        """Find a Notion page ID by note filename (without extension).

        Used for wiki-link resolution: ``[[Note Name]]`` -> page ID.
        Searches relative_path endings case-insensitively.
        """
        # Exact basename match (most common)
        rows = self._conn.execute(
            "SELECT notion_page_id, relative_path FROM sync_state"
        ).fetchall()
        note_lower = note_name.lower()
        for row in rows:
            path: str = row["relative_path"]
            # Strip directory and extension to get the note name
            basename = path.rsplit("/", 1)[-1]
            name_no_ext = basename.rsplit(".", 1)[0] if "." in basename else basename
            if name_no_ext.lower() == note_lower:
                return row["notion_page_id"]
        return None
