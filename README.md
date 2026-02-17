# Obsidian → Notion Sync

One-way sync tool that mirrors your Obsidian vault's folder/file hierarchy into Notion as nested pages under a top-level **"Work"** page.

## Features

- **Folder hierarchy mirroring**: each vault folder becomes a Notion page; notes become child pages.
- **Idempotent**: re-running updates changed pages, skips unchanged ones, and archives deleted notes.
- **Markdown conversion**: headings, paragraphs, bold/italic, code blocks, lists, task lists, tables, blockquotes, callouts, horizontal rules, links.
- **Obsidian-specific**: wiki links (`[[Note]]`, `[[Note|Alias]]`), embeds (`![[Note]]`), callouts (`> [!info]`), and YAML frontmatter.
- **Rename detection**: detects renamed/moved files via inode or content hash.
- **Sync state**: local SQLite database tracks what has been synced.
- **Rate limiting**: automatic retry with exponential backoff on Notion API 429/5xx errors.
- **Dry-run mode**: see what would happen without calling Notion.
- **Clean CLI**: `sync`, `status`, `doctor` commands with Rich output.

## Prerequisites

- Python 3.11+
- A Notion integration token
- A Notion page shared with your integration

## Setup

### 1. Create a Notion Integration

1. Go to [https://www.notion.so/my-integrations](https://www.notion.so/my-integrations).
2. Click **"New integration"**.
3. Give it a name (e.g., "Obsidian Sync"), select your workspace, and click **Submit**.
4. Copy the **"Internal Integration Secret"** — this is your `NOTION_TOKEN`.

### 2. Share a Notion Page with the Integration

1. In Notion, go to the page that will be the **parent** of your "Work" page (or the "Work" page itself).
2. Click the **"..."** menu in the top-right corner.
3. Select **"Connections"** → **"Add connections"** → find your integration and add it.

### 3. Get the Page ID

The page ID is the 32-character hex string in the Notion URL:

```
https://www.notion.so/Your-Page-Title-abc123def456abc123def456abc123de
                                       ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
                                       This is the page ID
```

You can also copy it from the **"Copy link"** option and extract the ID.

### 4. Install the Tool

```bash
cd obsidian-notion-sync
pip install -e .
```

### 5. Configure Environment

Create a `.env` file (or export environment variables):

```bash
cp .env.example .env
```

Edit `.env`:

```ini
NOTION_TOKEN=secret_your_token_here
VAULT_PATH=/path/to/your/obsidian/vault

# Option A: You already have a "Work" page — provide its ID directly
WORK_PAGE_ID=abc123def456...

# Option B: Provide a root page ID; the tool will find or create "Work" under it
ROOT_PAGE_ID=xyz789...
```

## Usage

### Sync

```bash
# Full sync
obsidian-notion-sync sync --vault /path/to/vault

# Dry run (no Notion changes)
obsidian-notion-sync sync --vault /path/to/vault --dry-run

# Verbose logging
obsidian-notion-sync sync --vault /path/to/vault --verbose

# Exclude additional folders
obsidian-notion-sync sync --vault /path/to/vault --exclude "Archive/**" --exclude "Drafts/**"

# Include only specific folders
obsidian-notion-sync sync --vault /path/to/vault --include "01 Daily/**" --include "02 Meetings/**"

# Specify page IDs directly
obsidian-notion-sync sync --vault /path/to/vault --work-page-id abc123...
obsidian-notion-sync sync --vault /path/to/vault --root-page-id xyz789...
```

### Status

```bash
# Show sync summary
obsidian-notion-sync status --vault /path/to/vault

# Show with file details
obsidian-notion-sync status --vault /path/to/vault --verbose
```

### Doctor

```bash
# Validate configuration and connectivity
obsidian-notion-sync doctor --vault /path/to/vault
```

## How It Works

### Sync Pipeline

The sync runs in five phases:

1. **Scan** — discovers all markdown files in the vault, computes SHA-256 content hashes, parses frontmatter.
2. **Hierarchy** — ensures the Notion folder-page structure exists (creates missing folders top-down).
3. **Sync** — for each file: skip if unchanged, create if new, update if modified, handle renames.
4. **Deletions** — archives Notion pages for files that no longer exist locally.
5. **Wiki-link post-pass** — re-renders pages that referenced notes created in this run, resolving previously unresolvable `[[wiki links]]`.

### State Database

Sync state is stored in `{vault}/.notion-sync/state.sqlite` with two tables:

- `sync_state`: maps each file's relative path to its Notion page ID, content hash, last sync time, and inode.
- `folder_pages`: maps each folder path to its Notion page ID.

### Notion Page Structure

```
Work (top-level page)
├── 00 Inbox (folder page)
│   └── Quick Note (note page)
├── 01 Daily (folder page)
│   └── 2026-02-16 (note page)
├── 02 Meetings (folder page)
│   └── 2026-02 (folder page)
│       └── 16-02-2026 - Team Sync (note page)
└── 03 Projects (folder page)
    └── Project Alpha (note page)
```

### Markdown Conversion

| Markdown | Notion Block |
|----------|-------------|
| `# Heading` | Heading 1/2/3 |
| Paragraphs | Paragraph |
| `**bold**` / `*italic*` | Styled rich text |
| `` `code` `` | Code annotation |
| ` ```lang ``` ` | Code block |
| `- item` | Bulleted list item |
| `1. item` | Numbered list item |
| `- [ ] task` | To-do block |
| `> quote` | Quote block |
| `> [!info]` | Callout block |
| `---` | Divider |
| `[text](url)` | Rich text link |
| `\|table\|` | Table block |
| `[[Note]]` | Link to Notion page (if synced) |
| `![[Note]]` | Styled reference link |

### Metadata Block

Each synced page includes a metadata callout at the top showing:
- Source path in the vault
- Note type, date, status, tags (from frontmatter)
- Last sync timestamp
- Content hash prefix

### Default Excludes

These paths are excluded by default:
- `.obsidian/**` (Obsidian config)
- `.git/**`
- `.notion-sync/**` (sync state)
- `99 Templates/**`

Override with `--exclude` and `--include` flags.

## Development

```bash
# Install with dev dependencies
pip install -e ".[dev]"

# Run tests
pytest tests/ -v

# Run with coverage
pytest tests/ --cov=obsidian_notion_sync --cov-report=term-missing
```

## Known Limitations

1. **No page move API**: Notion does not support moving a child page to a different parent via API. If you move a file to a different folder in Obsidian, the old Notion page is archived and a new one is created.

2. **No real properties on child pages**: Pages nested under pages (not in a database) don't support custom properties like SourcePath or Tags as true Notion properties. Metadata is embedded as a callout block at the top of each page instead.

3. **Wiki-link resolution is best-effort**: Links to notes that are excluded from sync, or that don't exist, render as styled plain text (italic). They'll be resolved on the next sync after the target note is created.

4. **Images**: Local images cannot be uploaded to Notion via the standard blocks API without using the File Upload API. External image URLs (https) work but are hotlinked — if the source goes down, the image breaks. The vault currently has no images, but this may matter if images are added later.

5. **Rate limits**: Notion allows ~3 requests/second per integration. A full initial sync takes a few minutes depending on vault size. Incremental syncs with few changes are fast (seconds).

6. **Block update is full replacement**: When a page's content changes, all existing blocks are deleted and new blocks are appended. There is no block-level diff/patch in the Notion API.

7. **2-level nesting per API request**: Notion limits block nesting to 2 levels per API call. Deeply nested lists are supported by making multiple sequential API calls, but this is slower.

8. **One-way sync only**: Changes made in Notion are overwritten on the next sync. This tool is Obsidian → Notion only.

9. **Rich text 2000-char limit**: Individual rich text segments are capped at 2000 characters by the Notion API. Long text is automatically split into multiple segments.

## Troubleshooting

### "Either WORK_PAGE_ID or ROOT_PAGE_ID must be set"

You need to configure at least one page ID. See [Setup step 3](#3-get-the-page-id).

### "401 Unauthorized" from Notion

Your `NOTION_TOKEN` is invalid or expired. Create a new integration secret.

### "404 Not Found" when accessing a page

The page isn't shared with your integration. Go to the page in Notion → "..." → "Connections" → add your integration.

### Rate limit errors (429)

The tool automatically retries with exponential backoff. If you see persistent rate limit errors, reduce `--max-workers` to 1 or wait a few minutes before retrying.

## Contributing

Contributions are welcome! Please open an [issue](https://github.com/isthiiii/obsidian-notion-sync/issues) to discuss any changes before submitting a pull request.

## License

[MIT](LICENSE)
