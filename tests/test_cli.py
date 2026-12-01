import anthropic
import httpx2
import pytest
from fakes import FakeClaude, FakeWeb, FakeYtjApi, raw_company
from sqlalchemy import select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from hakemusagentti import cli
from hakemusagentti.agents.channel import ChannelDecision
from hakemusagentti.cli import app
from hakemusagentti.config import load_secrets, load_settings
from hakemusagentti.db import make_engine
from hakemusagentti.models import Company, CompanyStatus, Contact

runner = CliRunner()
SITE = "https://www.esimerkki.fi"
CONTACT_PAGE = (
    "<html><body><a href='/yhteystiedot'>Yhteystiedot</a>"
    "<p>Rekrytoinnit: HR-päällikkö Maija Meikäläinen, maija@esimerkki.fi</p></body></html>"
)
CONTACT_ANSWER = ChannelDecision(
    accepts_open_applications="unknown",
    channel_type="contact_person",
    channel_url_or_address="maija@esimerkki.fi",
    evidence_url=f"{SITE}/",
    evidence_quote="HR-päällikkö Maija Meikäläinen",
    contact_name="Maija Meikäläinen",
    contact_role="HR-päällikkö",
    reason="A named HR manager with a work email.",
)


def add_company(db_path, **fields) -> None:
    runner.invoke(app, ["init-db"])
    with Session(make_engine(f"sqlite:///{db_path.as_posix()}")) as session:
        values = {"business_id": "1234567-8", "name": "Esimerkki Oy", "website": f"{SITE}/"}
        session.add(Company(**(values | fields)))
        session.commit()


@pytest.fixture
def fake_channel_services(monkeypatch) -> FakeClaude:
    """Make find-channel use a fake website and a fake Claude."""
    claude = FakeClaude(CONTACT_ANSWER)
    monkeypatch.setattr(
        cli, "make_web_fetcher", lambda settings: FakeWeb({f"{SITE}/": CONTACT_PAGE}).fetcher()
    )
    monkeypatch.setattr(cli, "make_claude", lambda api_key: claude)
    return claude


@pytest.fixture
def fake_ytj(monkeypatch) -> FakeYtjApi:
    """Make the CLI talk to a fake YTJ API instead of the real one."""
    api = FakeYtjApi(
        [
            raw_company("0000001-1", name="Ohjelmisto Oy", website="www.ohjelmisto.fi"),
            raw_company("0000002-2", name="Pankki Oyj", industry="64190", form="OYJ"),
        ],
        # One code for each industry in config/settings.yaml
        codes=("62100", "63100", "64190", "65110", "66120", "69102", "70100", "72100"),
    )
    monkeypatch.setattr(cli, "make_ytj_client", lambda settings: api.client())
    return api


def test_help_lists_commands():
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    commands = (
        "init-db",
        "show-config",
        "find",
        "find-channel",
        "no-channel-list",
        "purge-contacts",
    )
    for command in commands:
        assert command in result.output


def test_init_db_creates_the_database(db_path):
    result = runner.invoke(app, ["init-db"])
    assert result.exit_code == 0, result.output
    assert db_path.exists()
    assert "Created tables" in result.output


def test_init_db_twice_keeps_existing_tables():
    runner.invoke(app, ["init-db"])
    result = runner.invoke(app, ["init-db"])
    assert result.exit_code == 0, result.output
    assert "Already existed" in result.output
    assert "Created tables" not in result.output


def test_init_db_dry_run_writes_nothing(db_path):
    result = runner.invoke(app, ["init-db", "--dry-run"])
    assert result.exit_code == 0, result.output
    assert "CREATE TABLE companies" in result.output
    assert "nothing was written" in result.output
    assert not db_path.exists()


def test_show_config_never_prints_secret_values():
    result = runner.invoke(app, ["show-config"])
    assert result.exit_code == 0, result.output
    assert "claude-sonnet-5-5" in result.output
    assert "ANTHROPIC_API_KEY: set" in result.output
    assert "test-key-not-real" not in result.output


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        (None, "NOT SET"),
        ("sk-ant-api03-AbC-1_2x-QQ", "set, 24 characters, looks right"),
        ("ant-api03-AbC-1_2x-QQ", 'should start with "sk-ant-"'),
        ("sk-ant-api03-AbC 1_2x-QQ", "contains spaces"),
    ],
)
def test_api_key_format_is_described_without_showing_it(key, expected):
    from pydantic import SecretStr

    description = cli.describe_api_key(SecretStr(key) if key else None)
    assert expected in description
    assert "AbC" not in description  # the key itself is never shown


def test_show_config_masks_database_password(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://user:supersecret@localhost/db")
    result = runner.invoke(app, ["show-config"])
    assert result.exit_code == 0, result.output
    assert "supersecret" not in result.output
    assert "user:***@localhost" in result.output


def test_find_requires_init_db(fake_ytj, db_path):
    result = runner.invoke(app, ["find"])
    assert result.exit_code == 1
    assert "init-db" in result.output
    assert not db_path.exists()  # the check itself does not create the database file


def test_find_saves_and_shows_new_companies(fake_ytj):
    runner.invoke(app, ["init-db"])
    result = runner.invoke(app, ["find", "--limit", "5"])
    assert result.exit_code == 0, result.output
    assert "+ 0000001-1" in result.output
    assert "https://www.ohjelmisto.fi" in result.output
    assert "Saved 2 new companies" in result.output

    again = runner.invoke(app, ["find", "--limit", "5"])
    assert "Saved 0 new companies" in again.output
    assert "2 already known" in again.output


def test_find_dry_run_writes_nothing(fake_ytj):
    runner.invoke(app, ["init-db"])
    result = runner.invoke(app, ["find", "--dry-run"])
    assert result.exit_code == 0, result.output
    assert "Would save 2 new companies" in result.output
    assert "nothing was written" in result.output
    assert "Saved 2" in runner.invoke(app, ["find"]).output  # still new: nothing was saved


def test_find_reports_api_errors(fake_ytj):
    runner.invoke(app, ["init-db"])
    fake_ytj.fail_after = 0
    result = runner.invoke(app, ["find"])
    assert result.exit_code == 1
    assert "YTJ API error" in result.output


def test_find_reports_unknown_industry_code(fake_ytj, monkeypatch):
    runner.invoke(app, ["init-db"])
    settings = load_settings()
    settings.finder.industry_codes = ["99"]
    monkeypatch.setattr(cli, "load_settings", lambda: settings)
    result = runner.invoke(app, ["find"])
    assert result.exit_code == 1
    assert "No TOL industry code starts with '99'" in result.output


def test_find_channel_needs_an_api_key(db_path, monkeypatch):
    add_company(db_path)
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    # Read only real environment variables, so that a real .env cannot interfere.
    monkeypatch.setattr(cli, "load_secrets", lambda: load_secrets(env_file=None))
    result = runner.invoke(app, ["find-channel"])
    assert result.exit_code == 1
    assert "ANTHROPIC_API_KEY is not set" in result.output


def test_find_channel_shows_and_saves_the_channel(db_path, fake_channel_services):
    add_company(db_path)
    result = runner.invoke(app, ["find-channel", "--limit", "5"])
    assert result.exit_code == 0, result.output
    assert "contact_person: maija@esimerkki.fi" in result.output
    assert 'evidence: https://www.esimerkki.fi/ "HR-päällikkö Maija Meikäläinen"' in result.output
    assert "Checked 1: 1 channel found" in result.output
    assert "1000 input and 200 output tokens" in result.output
    assert "No new companies" in runner.invoke(app, ["find-channel"]).output  # all checked


def test_find_channel_dry_run(db_path, fake_channel_services):
    add_company(db_path)
    result = runner.invoke(app, ["find-channel", "--dry-run"])
    assert "contact_person: maija@esimerkki.fi" in result.output
    assert "nothing was written" in result.output
    with Session(make_engine(f"sqlite:///{db_path.as_posix()}")) as session:
        assert session.scalar(select(Company)).status is CompanyStatus.NEW


def test_no_channel_list(db_path):
    add_company(db_path, status=CompanyStatus.NO_CHANNEL, skip_reason="No careers page.")
    result = runner.invoke(app, ["no-channel-list"])
    assert "1234567-8  Esimerkki Oy" in result.output
    assert "No careers page." in result.output
    assert "1 companies" in result.output
    assert "0 companies" in runner.invoke(app, ["no-channel-list", "--skipped"]).output


def test_purge_contacts(db_path, fake_channel_services):
    add_company(db_path)
    runner.invoke(app, ["find-channel"])

    dry = runner.invoke(app, ["purge-contacts", "--dry-run"])
    assert "1 contact persons" in dry.output and "nothing was deleted" in dry.output

    cancelled = runner.invoke(app, ["purge-contacts"], input="n\n")
    assert cancelled.exit_code == 1  # "Aborted!"

    result = runner.invoke(app, ["purge-contacts"], input="y\n")
    assert result.exit_code == 0, result.output
    assert "Deleted." in result.output
    with Session(make_engine(f"sqlite:///{db_path.as_posix()}")) as session:
        assert session.scalar(select(Contact)) is None


def api_error(error_class, status: int, message: str) -> anthropic.APIStatusError:
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    return error_class(message, response=httpx2.Response(status, request=request), body=None)


@pytest.mark.parametrize(
    ("error", "explanation"),
    [
        (api_error(anthropic.AuthenticationError, 401, "invalid x-api-key"), "API key was not"),
        (
            api_error(anthropic.BadRequestError, 400, "Your credit balance is too low."),
            "credit has run out",
        ),
        (api_error(anthropic.RateLimitError, 429, "Too many requests"), "rate limit"),
        (api_error(anthropic.NotFoundError, 404, "model: claude-x"), "model is not available"),
        (api_error(anthropic.InternalServerError, 500, "Internal error"), "temporary problem"),
    ],
)
def test_api_errors_are_explained(error, explanation):
    assert explanation in cli.explain_api_error(error)


def test_find_channel_stops_on_api_error_and_explains_it(db_path, monkeypatch):
    add_company(db_path)
    error = api_error(anthropic.AuthenticationError, 401, "invalid x-api-key")
    monkeypatch.setattr(
        cli, "make_web_fetcher", lambda settings: FakeWeb({f"{SITE}/": CONTACT_PAGE}).fetcher()
    )
    monkeypatch.setattr(cli, "make_claude", lambda api_key: FakeClaude(error=error))

    result = runner.invoke(app, ["find-channel"])

    assert result.exit_code == 1
    assert "Claude API error, stopped. The API key was not accepted" in result.output
    assert "Details:" in result.output and "invalid x-api-key" in result.output
    with Session(make_engine(f"sqlite:///{db_path.as_posix()}")) as session:
        assert session.scalar(select(Company)).status is CompanyStatus.NEW  # tried again next time


def test_invalid_settings_give_a_clear_error(tmp_path, monkeypatch):
    broken = tmp_path / "settings.yaml"
    broken.write_text("limits:\n  max_new_aplications_per_day: 5\n", encoding="utf-8")
    monkeypatch.setattr(cli, "load_settings", lambda: load_settings(broken))
    result = runner.invoke(app, ["show-config"])
    assert result.exit_code == 1
    assert "max_new_aplications_per_day" in result.output
