"""CLI interface built with Typer + Rich."""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Annotated, Optional

import typer
from dotenv import load_dotenv
from rich.console import Console
from rich.logging import RichHandler
from rich.table import Table

from obsidian_notion_sync.config import SyncSettings
from obsidian_notion_sync.models import SyncResult
from obsidian_notion_sync.state import StateDB

app = typer.Typer(
    name="obsidian-notion-sync",
    help="One-way sync from an Obsidian vault to Notion.",
    no_args_is_help=True,
)
console = Console()

# ---------------------------------------------------------------
# Shared options
# ---------------------------------------------------------------

VaultOpt = Annotated[
    Optional[Path],
    typer.Option("--vault", help="Path to the Obsidian vault root."),
]
WorkPageOpt = Annotated[
    Optional[str],
    typer.Option("--work-page-id", help="Notion page ID for the 'Work' page."),
]
RootPageOpt = Annotated[
    Optional[str],
    typer.Option("--root-page-id", help="Notion root page ID (parent of Work)."),
]
ExcludeOpt = Annotated[
    Optional[list[str]],
    typer.Option("--exclude", help="Glob pattern to exclude (repeatable)."),
]
IncludeOpt = Annotated[
    Optional[list[str]],
    typer.Option("--include", help="Glob pattern to include (repeatable)."),
]
DryRunOpt = Annotated[
    bool,
    typer.Option("--dry-run", help="Compute changes without calling Notion API."),
]
VerboseOpt = Annotated[
    bool,
    typer.Option("--verbose", "-v", help="Enable debug logging."),
]
MaxWorkersOpt = Annotated[
    int,
    typer.Option("--max-workers", help="Thread pool size for vault scanning."),
]


def _setup_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(message)s",
        datefmt="[%X]",
        handlers=[RichHandler(console=console, rich_tracebacks=True, show_path=False)],
    )
    # Suppress noisy libraries
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("notion_client").setLevel(logging.WARNING)


def _build_settings(
    vault: Path | None,
    work_page_id: str | None,
    root_page_id: str | None,
    exclude: list[str] | None,
    include: list[str] | None,
    dry_run: bool,
    verbose: bool,
    max_workers: int,
) -> SyncSettings:
    """Build a SyncSettings, layering CLI args over env vars."""
    # Load .env from vault dir or current dir
    if vault:
        env_path = vault / ".env"
        if env_path.exists():
            load_dotenv(env_path)
    load_dotenv()  # also try cwd

    overrides: dict = {}
    if vault:
        overrides["vault_path"] = vault
    if work_page_id:
        overrides["work_page_id"] = work_page_id
    if root_page_id:
        overrides["root_page_id"] = root_page_id
    if dry_run:
        overrides["dry_run"] = True
    if verbose:
        overrides["verbose"] = True
    if max_workers != 4:
        overrides["max_workers"] = max_workers

    settings = SyncSettings(**overrides)

    # Merge CLI exclude/include with defaults
    if exclude:
        settings.exclude_globs.extend(exclude)
    if include:
        settings.include_globs.extend(include)

    return settings


def _print_summary(result: SyncResult, dry_run: bool) -> None:
    """Print a Rich summary table."""
    prefix = "[DRY RUN] " if dry_run else ""
    table = Table(title=f"{prefix}Sync Summary", show_header=True)
    table.add_column("Action", style="bold")
    table.add_column("Count", justify="right")

    table.add_row("Created", str(result.created), style="green")
    table.add_row("Updated", str(result.updated), style="yellow")
    table.add_row("Skipped", str(result.skipped), style="dim")
    table.add_row("Archived", str(result.archived), style="red")
    table.add_row("Renamed", str(result.renamed), style="cyan")
    table.add_row("Errors", str(result.errors), style="bold red" if result.errors else "dim")
    table.add_row("Total", str(result.total_processed), style="bold")

    console.print()
    console.print(table)

    if result.error_details:
        console.print()
        console.print("[bold red]Errors:[/bold red]")
        for detail in result.error_details:
            console.print(f"  - {detail}")


# ---------------------------------------------------------------
# Commands
# ---------------------------------------------------------------


@app.command()
def sync(
    vault: VaultOpt = None,
    work_page_id: WorkPageOpt = None,
    root_page_id: RootPageOpt = None,
    exclude: ExcludeOpt = None,
    include: IncludeOpt = None,
    dry_run: DryRunOpt = False,
    verbose: VerboseOpt = False,
    max_workers: MaxWorkersOpt = 4,
) -> None:
    """Sync the Obsidian vault to Notion."""
    _setup_logging(verbose)

    try:
        settings = _build_settings(
            vault, work_page_id, root_page_id,
            exclude, include, dry_run, verbose, max_workers,
        )
        settings.validate_page_ids()
    except Exception as exc:
        console.print(f"[bold red]Configuration error:[/bold red] {exc}")
        raise typer.Exit(code=1)

    from obsidian_notion_sync.sync_engine import SyncEngine

    engine = SyncEngine(settings)
    try:
        result = engine.run()
    finally:
        engine.close()

    _print_summary(result, dry_run)

    if result.errors:
        raise typer.Exit(code=1)


@app.command()
def status(
    vault: VaultOpt = None,
    verbose: VerboseOpt = False,
) -> None:
    """Show sync status: counts, last sync time, synced files."""
    _setup_logging(verbose)
    load_dotenv()

    vault_path = (vault or Path(".")).expanduser().resolve()
    db_path = vault_path / ".notion-sync" / "state.sqlite"

    if not db_path.exists():
        console.print("[yellow]No sync state found.[/yellow] Run 'sync' first.")
        raise typer.Exit(code=0)

    db = StateDB(db_path)
    try:
        last_sync = db.get_last_sync_time()
        file_count = db.file_count()
        folder_count = db.folder_count()
        files = db.get_all_files()
    finally:
        db.close()

    console.print()
    console.print(f"[bold]Vault:[/bold]        {vault_path}")
    console.print(f"[bold]Last sync:[/bold]    {last_sync or 'never'}")
    console.print(f"[bold]Synced files:[/bold] {file_count}")
    console.print(f"[bold]Folders:[/bold]      {folder_count}")

    if files and verbose:
        console.print()
        table = Table(title="Synced Files", show_header=True)
        table.add_column("Path", style="cyan")
        table.add_column("Notion Page ID", style="dim")
        table.add_column("Last Synced", style="green")
        for f in sorted(files, key=lambda x: x.relative_path):
            table.add_row(f.relative_path, f.notion_page_id[:12] + "...", f.last_synced[:19])
        console.print(table)


@app.command()
def doctor(
    vault: VaultOpt = None,
    work_page_id: WorkPageOpt = None,
    root_page_id: RootPageOpt = None,
    verbose: VerboseOpt = False,
) -> None:
    """Validate configuration: token, permissions, parent page access."""
    _setup_logging(verbose)

    try:
        settings = _build_settings(
            vault, work_page_id, root_page_id,
            None, None, False, verbose, 4,
        )
    except Exception as exc:
        console.print(f"[bold red]Configuration error:[/bold red] {exc}")
        raise typer.Exit(code=1)

    from obsidian_notion_sync.notion_api import NotionAPI

    api = NotionAPI(token=settings.notion_token.get_secret_value())

    # Check 1: Token validity
    console.print("[bold]1. Checking API token...[/bold]", end=" ")
    try:
        user = api.check_connection()
        bot_name = user.get("name", "unknown")
        console.print(f"[green]OK[/green] (bot: {bot_name})")
    except Exception as exc:
        console.print(f"[red]FAILED[/red]: {exc}")
        raise typer.Exit(code=1)

    # Check 2: Vault path
    console.print("[bold]2. Checking vault path...[/bold]", end=" ")
    if settings.vault_path.is_dir():
        console.print(f"[green]OK[/green] ({settings.vault_path})")
    else:
        console.print(f"[red]FAILED[/red]: {settings.vault_path} is not a directory")
        raise typer.Exit(code=1)

    # Check 3: Page access
    page_id = settings.work_page_id or settings.root_page_id
    if page_id:
        console.print("[bold]3. Checking page access...[/bold]", end=" ")
        try:
            page = api.get_page(page_id)
            archived = page.get("archived", False)
            if archived:
                console.print("[yellow]WARNING[/yellow]: Page is archived")
            else:
                console.print("[green]OK[/green]")
        except Exception as exc:
            console.print(f"[red]FAILED[/red]: {exc}")
            console.print(
                "  Ensure the page is shared with your integration. "
                "In Notion, open the page > ... > Connections > Add your integration."
            )
            raise typer.Exit(code=1)
    else:
        console.print("[bold]3. Checking page access...[/bold] [yellow]SKIPPED[/yellow] (no page ID configured)")

    # Check 4: State DB
    console.print("[bold]4. Checking state directory...[/bold]", end=" ")
    try:
        settings.ensure_state_dir()
        console.print(f"[green]OK[/green] ({settings.state_dir})")
    except Exception as exc:
        console.print(f"[red]FAILED[/red]: {exc}")
        raise typer.Exit(code=1)

    console.print()
    console.print("[bold green]All checks passed.[/bold green]")


if __name__ == "__main__":
    app()
