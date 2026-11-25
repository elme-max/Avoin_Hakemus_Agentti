from typer.testing import CliRunner

from hakemusagentti import cli
from hakemusagentti.cli import app
from hakemusagentti.config import load_settings

runner = CliRunner()


def test_help_lists_commands():
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "init-db" in result.output
    assert "show-config" in result.output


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


def test_invalid_settings_give_a_clear_error(tmp_path, monkeypatch):
    broken = tmp_path / "settings.yaml"
    broken.write_text("limits:\n  max_new_aplications_per_day: 5\n", encoding="utf-8")
    monkeypatch.setattr(cli, "load_settings", lambda: load_settings(broken))
    result = runner.invoke(app, ["show-config"])
    assert result.exit_code == 1
    assert "max_new_aplications_per_day" in result.output
