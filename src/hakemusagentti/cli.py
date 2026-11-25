"""Command line interface.

Each command is a plain function. Typer turns the function signature (type
hints and defaults) into command line options and help texts.
"""

from typing import Annotated

import typer
import yaml
from pydantic import ValidationError
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from hakemusagentti import db
from hakemusagentti.agents.finder import find_companies
from hakemusagentti.config import DEFAULT_SETTINGS_PATH, Settings, load_secrets, load_settings
from hakemusagentti.integrations.ytj import YtjClient, YtjCompany

app = typer.Typer(
    no_args_is_help=True,
    # Typer's pretty error output would print local variables, which can
    # include API keys. Keep tracebacks, hide the variables.
    pretty_exceptions_show_locals=False,
)

# Every command that writes anywhere takes --dry-run. One shared definition.
DryRun = Annotated[
    bool,
    typer.Option("--dry-run", help="Show what would be done, without writing anything."),
]


@app.callback()
def main() -> None:
    """Hakemusagentti: finds companies and prepares open applications.

    Never sends email: it only creates drafts that you send yourself.
    """


def _settings_or_exit() -> Settings:
    try:
        return load_settings()
    except (OSError, yaml.YAMLError, ValidationError) as error:
        typer.echo(f"Cannot load settings from {DEFAULT_SETTINGS_PATH}:\n{error}", err=True)
        raise typer.Exit(code=1) from error


def _engine_or_exit() -> Engine:
    engine = db.make_engine(load_secrets().database_url)
    if not db.is_initialized(engine):
        typer.echo("The database is not set up yet. Run first: hakemusagentti init-db", err=True)
        raise typer.Exit(code=1)
    return engine


def make_ytj_client(settings: Settings) -> YtjClient:
    """A separate function so that the tests can replace it with a mocked client."""
    return YtjClient.create(settings.http)


@app.command()
def init_db(dry_run: DryRun = False) -> None:
    """Create the database tables. Safe to run again: existing data is kept."""
    database_url = load_secrets().database_url
    typer.echo(f"Database: {db.display_url(database_url)}")
    engine = db.make_engine(database_url)

    if dry_run:
        for statement in db.schema_sql(engine):
            typer.echo(f"{statement};\n")
        typer.echo("Dry run: nothing was written.")
        return

    created, already_existing = db.init_db(engine)
    if created:
        typer.echo(f"Created tables: {', '.join(created)}")
    if already_existing:
        typer.echo(f"Already existed (kept as is): {', '.join(already_existing)}")


@app.command()
def find(
    limit: Annotated[int, typer.Option(min=1, help="How many new companies to add at most.")] = 50,
    dry_run: DryRun = False,
) -> None:
    """Find new companies in the YTJ open data (PRH) and save them without duplicates."""
    settings = _settings_or_exit()
    engine = _engine_or_exit()
    typer.echo(f"Searching YTJ for up to {limit} new companies (a few seconds per request)...")

    def show(company: YtjCompany) -> None:
        typer.echo(
            f"+ {company.business_id}  {company.company_form or '':<3}  "
            f"{company.industry_code or '-':<5}  {company.name}  {company.website or ''}"
        )

    with make_ytj_client(settings) as ytj, Session(engine) as session:
        try:
            result = find_companies(
                session, ytj, settings.finder, limit=limit, dry_run=dry_run, on_found=show
            )
        except ValueError as error:  # e.g. an industry code in settings.yaml that does not exist
            typer.echo(f"Check finder.industry_codes in settings.yaml: {error}", err=True)
            raise typer.Exit(code=1) from error
        requests = ytj.request_count

    verb = "Would save" if dry_run else "Saved"
    typer.echo(
        f"\n{verb} {len(result.new_companies)} new companies. Checked {result.checked}: "
        f"{result.already_known} already known, {result.not_matching} inactive or not "
        f"matching. {requests} API requests."
    )
    if dry_run:
        typer.echo("Dry run: nothing was written.")
    if result.error:
        typer.echo(result.error, err=True)
        raise typer.Exit(code=1)


@app.command()
def show_config() -> None:
    """Show the loaded settings and which secrets are set (never their values)."""
    settings = _settings_or_exit()
    secrets = load_secrets()

    typer.echo(f"# {DEFAULT_SETTINGS_PATH}")
    typer.echo(
        yaml.safe_dump(settings.model_dump(mode="json"), allow_unicode=True, sort_keys=False)
    )
    typer.echo("# Secrets (.env or environment variables)")
    typer.echo(f"ANTHROPIC_API_KEY: {'set' if secrets.anthropic_api_key else 'NOT SET'}")
    typer.echo(f"DATABASE_URL: {db.display_url(secrets.database_url)}")
