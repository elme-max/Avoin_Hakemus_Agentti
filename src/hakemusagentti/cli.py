"""Command line interface.

Each command is a plain function. Typer turns the function signature (type
hints and defaults) into command line options and help texts.
"""

import itertools
from collections import Counter
from typing import Annotated

import anthropic
import typer
import yaml
from pydantic import SecretStr, ValidationError
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from hakemusagentti import db
from hakemusagentti.agents.channel import ChannelResult, find_channels, purge_contact_data
from hakemusagentti.agents.finder import find_companies
from hakemusagentti.config import DEFAULT_SETTINGS_PATH, Settings, load_secrets, load_settings
from hakemusagentti.integrations.llm import Claude
from hakemusagentti.integrations.web import WebFetcher
from hakemusagentti.integrations.ytj import YtjClient, YtjCompany
from hakemusagentti.models import ChannelType, Company, CompanyStatus, Contact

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


# The make_* functions are separate so that the tests can replace them with fakes.


def make_ytj_client(settings: Settings) -> YtjClient:
    return YtjClient.create(settings.http)


def make_web_fetcher(settings: Settings) -> WebFetcher:
    return WebFetcher.create(settings.http, settings.channel.blocked_domains)


def make_claude(api_key: str) -> Claude:
    return Claude.create(api_key)


def explain_api_error(error: anthropic.APIError) -> str:
    """A short explanation of a Claude API error, and what to do about it."""
    status = getattr(error, "status_code", None)
    if isinstance(error, anthropic.AuthenticationError):
        return (
            "The API key was not accepted. Check ANTHROPIC_API_KEY in .env: "
            "the whole key on one line, without quotes."
        )
    if status == 402 or "credit balance" in str(error).lower():
        return (
            "Your API credit has run out or was never added. Buy credit at "
            "console.anthropic.com (Billing). A Claude.ai subscription does not cover the API."
        )
    if isinstance(error, anthropic.RateLimitError):
        return (
            "Your account's rate limit or spend limit was reached. New accounts have low "
            "limits: wait a minute and try a smaller --limit, or check Limits in the Console."
        )
    if isinstance(error, anthropic.NotFoundError):
        return "The model is not available to your account. Check the models in settings.yaml."
    if isinstance(error, anthropic.PermissionDeniedError):
        return "This API key is not allowed to do this. Check the key's workspace in the Console."
    if isinstance(error, anthropic.APIConnectionError):
        return "The Claude API could not be reached. Check your internet connection."
    if status is not None and status >= 500:
        return "The Claude API had a temporary problem. Try again in a while."
    return "The request was not accepted. The details below tell why."


def _claude_or_exit() -> Claude:
    api_key = load_secrets().anthropic_api_key
    if api_key is None:
        typer.echo("ANTHROPIC_API_KEY is not set. Add it to .env (see .env.example).", err=True)
        raise typer.Exit(code=1)
    return make_claude(api_key.get_secret_value())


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
def find_channel(
    limit: Annotated[int, typer.Option(min=1, help="How many new companies to check.")] = 20,
    dry_run: DryRun = False,
) -> None:
    """Find the official application channel of new companies (always before research)."""
    settings = _settings_or_exit()
    engine = _engine_or_exit()
    claude = _claude_or_exit()
    number = itertools.count(1)

    def show(result: ChannelResult) -> None:
        searched = " (found by web search)" if result.website_found_by_search else ""
        typer.echo(f"\n[{next(number)}] {result.company.name} ({result.company.business_id})")
        typer.echo(f"  website: {result.website or '-'}{searched}")
        if result.status is CompanyStatus.CHANNEL_FOUND:
            typer.echo(f"  {result.channel_type.value}: {result.address}")
            typer.echo(f'  evidence: {result.evidence_url} "{result.evidence_quote}"')
        else:
            typer.echo(f"  {result.status.value}: {result.reason}")

    typer.echo(f"Checking up to {limit} new companies...")
    try:
        with make_web_fetcher(settings) as web, Session(engine) as session:
            results = find_channels(session, web, claude, settings, limit, dry_run, on_result=show)
    except anthropic.APIError as error:  # e.g. no credit left, or the API is down
        typer.echo(f"\nClaude API error, stopped. {explain_api_error(error)}", err=True)
        typer.echo(f"Details: {error}", err=True)
        raise typer.Exit(code=1) from error
    finally:
        for note in claude.notes:
            typer.echo(f"Note: {note}")

    if not results:
        typer.echo("No new companies to check. Run find first.")
        return
    statuses = Counter(result.status for result in results)
    calls = [call for result in results for call in result.calls]
    typer.echo(
        f"\nChecked {len(results)}: {statuses[CompanyStatus.CHANNEL_FOUND]} channel found, "
        f"{statuses[CompanyStatus.NO_CHANNEL]} no channel, "
        f"{statuses[CompanyStatus.SKIPPED]} refuse open applications."
    )
    typer.echo(
        f"Claude: {sum(call.input_tokens for call in calls)} input and "
        f"{sum(call.output_tokens for call in calls)} output tokens, "
        f"{sum(call.web_searches for call in calls)} web searches."
    )
    if dry_run:
        typer.echo("Dry run: nothing was written.")


@app.command()
def no_channel_list(
    skipped: Annotated[
        bool, typer.Option("--skipped", help="List the companies that refuse open applications.")
    ] = False,
) -> None:
    """List the companies without an official application channel, for you to decide."""
    engine = _engine_or_exit()
    status = CompanyStatus.SKIPPED if skipped else CompanyStatus.NO_CHANNEL
    with Session(engine) as session:
        companies = session.scalars(
            select(Company).where(Company.status == status).order_by(Company.name)
        ).all()
        for company in companies:
            typer.echo(f"{company.business_id}  {company.name}  {company.website or '-'}")
            typer.echo(f"    {company.skip_reason or ''}")
    typer.echo(f"\n{len(companies)} companies.")


@app.command()
def purge_contacts(
    dry_run: DryRun = False,
    yes: Annotated[bool, typer.Option("--yes", help="Do not ask for confirmation.")] = False,
) -> None:
    """Delete the stored personal data of contact persons (GDPR), when the job search is over."""
    engine = _engine_or_exit()
    with Session(engine) as session:
        contacts = len(session.scalars(select(Contact)).all())
        companies = len(
            session.scalars(
                select(Company).where(Company.channel_type == ChannelType.CONTACT_PERSON)
            ).all()
        )
        typer.echo(
            f"{contacts} contact persons, and the addresses of {companies} companies "
            "whose channel is a contact person."
        )
        if dry_run:
            typer.echo("Dry run: nothing was deleted.")
            return
        if contacts == 0 and companies == 0:
            return
        if not yes:
            typer.confirm("Delete this personal data permanently?", abort=True)
        purge_contact_data(session)
    typer.echo("Deleted.")


def describe_api_key(key: SecretStr | None) -> str:
    """Tell whether the key looks right, without showing the key itself."""
    if key is None:
        return "NOT SET"
    value = key.get_secret_value()
    problems = []
    if not value.startswith("sk-ant-"):
        problems.append('should start with "sk-ant-" (the hyphens are part of the key)')
    if any(char.isspace() or char in "\"'" for char in value):
        problems.append("contains spaces or quote marks")
    verdict = "CHECK: " + "; ".join(problems) if problems else "looks right"
    return f"set, {len(value)} characters, {verdict}"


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
    typer.echo(f"ANTHROPIC_API_KEY: {describe_api_key(secrets.anthropic_api_key)}")
    typer.echo(f"DATABASE_URL: {db.display_url(secrets.database_url)}")
