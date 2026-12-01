from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from hakemusagentti.config import PROJECT_ROOT, load_secrets, load_settings


def write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


# --- settings.yaml ------------------------------------------------------------


def test_repository_settings_file_is_valid():
    settings = load_settings()  # the real config/settings.yaml
    assert settings.limits.max_new_applications_per_day == 10
    assert settings.models.research == "claude-sonnet-5-5"
    assert settings.models.writing == "claude-sonnet-5-5"
    assert settings.models.classification == "claude-haiku-5-5"


def test_repository_finder_settings_match_the_spec():
    finder = load_settings().finder
    assert finder.municipalities == ["Helsinki"]
    assert finder.industry_codes == ["62", "63", "64", "65", "66", "69", "70", "72"]
    assert set(finder.company_forms) == {"OY", "OYJ"}


def test_empty_settings_file_uses_defaults(tmp_path):
    settings = load_settings(write(tmp_path / "settings.yaml", ""))
    assert settings.limits.max_new_applications_per_day == 10
    assert settings.http.delay_seconds == 1.0


def test_unquoted_industry_code_is_an_error(tmp_path):
    # In YAML, an unquoted 62 is a number. Codes must be text ("01" keeps its zero).
    path = write(tmp_path / "settings.yaml", "finder:\n  industry_codes: [62]\n")
    with pytest.raises(ValidationError, match="valid string"):
        load_settings(path)


def test_malformed_industry_code_is_an_error(tmp_path):
    path = write(tmp_path / "settings.yaml", 'finder:\n  industry_codes: ["6x"]\n')
    with pytest.raises(ValidationError, match="pattern"):
        load_settings(path)


def test_too_short_delay_is_an_error(tmp_path):
    path = write(tmp_path / "settings.yaml", "http:\n  delay_seconds: 0.1\n")
    with pytest.raises(ValidationError, match="greater than or equal to 0.5"):
        load_settings(path)


def test_typo_in_a_key_is_an_error(tmp_path):
    path = write(tmp_path / "settings.yaml", "limits:\n  max_new_aplications_per_day: 5\n")
    with pytest.raises(ValidationError, match="max_new_aplications_per_day"):
        load_settings(path)


def test_invalid_value_is_an_error(tmp_path):
    path = write(tmp_path / "settings.yaml", "limits:\n  max_new_applications_per_day: 0\n")
    with pytest.raises(ValidationError, match="greater than or equal to 1"):
        load_settings(path)


def test_relative_paths_are_resolved_from_project_root(tmp_path):
    path = write(tmp_path / "settings.yaml", "paths:\n  pdf_dir: somewhere/pdf\n")
    settings = load_settings(path)
    assert settings.paths.pdf_dir == PROJECT_ROOT / "somewhere" / "pdf"
    assert settings.paths.profile == PROJECT_ROOT / "config" / "profile.yaml"  # default too


# --- secrets (.env) -------------------------------------------------------------


def test_secret_is_read_from_environment_and_hidden_when_printed(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-secret")
    secrets = load_secrets(env_file=None)
    assert secrets.anthropic_api_key.get_secret_value() == "sk-ant-secret"
    assert "sk-ant-secret" not in repr(secrets)
    assert "sk-ant-secret" not in str(secrets.anthropic_api_key)


def test_env_file_is_read_but_environment_variable_wins(tmp_path, monkeypatch, db_path):
    env_file = write(
        tmp_path / ".env", "ANTHROPIC_API_KEY=from-file\nDATABASE_URL=sqlite:///from-file.db\n"
    )
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    secrets = load_secrets(env_file=env_file)
    assert secrets.anthropic_api_key.get_secret_value() == "from-file"  # only in the file
    assert secrets.database_url == f"sqlite:///{db_path.as_posix()}"  # env variable wins


def test_empty_value_counts_as_not_set(tmp_path, monkeypatch):
    env_file = write(tmp_path / ".env", "ANTHROPIC_API_KEY=\n")
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    assert load_secrets(env_file=env_file).anthropic_api_key is None


# --- project rules ----------------------------------------------------------------


def test_env_file_is_gitignored_and_example_has_no_real_keys():
    ignored = (PROJECT_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert ".env" in ignored
    example = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8")
    assert "ANTHROPIC_API_KEY=\n" in example
    assert "sk-ant-" not in example


def test_channel_rules_in_settings():
    channel = load_settings().channel
    assert "linkedin.com" in channel.blocked_domains  # project rule: no LinkedIn scraping
    assert "google.com" in channel.blocked_domains  # ...and no Google Maps
    assert channel.max_pages_per_company >= 1


def test_prompts_exist_and_fill_in():
    from hakemusagentti.prompts import load_prompt

    prompts_dir = load_settings().paths.prompts_dir
    assert "Never guess" in load_prompt(prompts_dir, "channel_v1")
    search = load_prompt(
        prompts_dir, "website_search_v1", name="Esimerkki Oy", business_id="1234567-8",
        municipality="Helsinki",
    )  # fmt: skip
    assert "Esimerkki Oy" in search and "1234567-8" in search and "$" not in search


def test_profile_is_valid_and_every_rule_is_plain_text():
    path = PROJECT_ROOT / "config" / "profile.yaml"
    profile = yaml.safe_load(path.read_text(encoding="utf-8"))
    for key in ("name", "strengths", "accuracy_rules", "style_rules"):
        assert profile[key], f"profile.yaml: {key} is missing or empty"
    # An unquoted list item like `- SQL: something` would become a dict, not text.
    items = profile["strengths"] + profile["accuracy_rules"] + profile["style_rules"]
    assert all(isinstance(item, str) for item in items)
