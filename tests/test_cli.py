import pytest
from fakes import FakeYtjApi, raw_company
from typer.testing import CliRunner

from hakemusagentti import cli
from hakemusagentti.cli import app
from hakemusagentti.config import load_settings

runner = CliRunner()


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
    for command in ("init-db", "show-config", "find"):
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


def test_invalid_settings_give_a_clear_error(tmp_path, monkeypatch):
    broken = tmp_path / "settings.yaml"
    broken.write_text("limits:\n  max_new_aplications_per_day: 5\n", encoding="utf-8")
    monkeypatch.setattr(cli, "load_settings", lambda: load_settings(broken))
    result = runner.invoke(app, ["show-config"])
    assert result.exit_code == 1
    assert "max_new_aplications_per_day" in result.output
