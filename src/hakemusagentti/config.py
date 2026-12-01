"""Settings loading.

Two sources, on purpose:

- config/settings.yaml: what the system does (search filters, limits, models, paths).
  Version-controlled. No secrets.
- .env file or environment variables: secrets (API keys, database password).
  Never version-controlled. A real environment variable wins over .env.
"""

from pathlib import Path
from typing import Annotated

import yaml
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# This file is src/hakemusagentti/config.py, so parents[2] is the project root.
# Resolving paths from here (not from the current working directory) makes
# the commands work from any folder, e.g. when started by a scheduler.
PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SETTINGS_PATH = PROJECT_ROOT / "config" / "settings.yaml"
DEFAULT_ENV_FILE = PROJECT_ROOT / ".env"
DEFAULT_DATABASE_URL = f"sqlite:///{(PROJECT_ROOT / 'data' / 'hakemusagentti.db').as_posix()}"


class StrictModel(BaseModel):
    """Base for settings sections: an unknown key (typo) is an error, not ignored."""

    model_config = ConfigDict(extra="forbid")


class FinderSettings(StrictModel):
    """What to search for in the YTJ open data (stage 1)."""

    # Matched by the YTJ API against the city of the company's address.
    municipalities: list[str] = ["Helsinki"]
    # TOL industry codes: 2 digits = a whole division, up to 5 digits = one exact code.
    # Strings, not numbers: in YAML an unquoted 62 is a number, and "01" would lose its zero.
    industry_codes: list[Annotated[str, Field(pattern=r"^\d{2,5}$")]] = [
        "62", "63", "64", "65", "66", "69", "70", "72"
    ]  # fmt: skip
    # Searched in this order. OYJ first: public companies are large employers.
    company_forms: list[str] = ["OYJ", "OY"]

    @field_validator("company_forms")
    @classmethod
    def uppercase(cls, forms: list[str]) -> list[str]:
        return [form.upper() for form in forms]


class HttpSettings(StrictModel):
    """How we behave towards other people's servers."""

    # Sent with every request so that the server owner can see who is asking.
    user_agent: str = "Hakemusagentti/0.1 (personal job search tool)"
    # Pause between two requests to the same service. At least 0.5 s, to stay polite.
    delay_seconds: float = Field(default=1.0, ge=0.5)
    timeout_seconds: float = Field(default=30.0, gt=0)


class ChannelSettings(StrictModel):
    """How the channel agent looks for the official application channel (stage 2)."""

    # Home page + careers, contact and open application pages, per company.
    max_pages_per_company: int = Field(default=6, ge=1, le=20)
    # Web searches per company when YTJ has no website.
    max_web_searches: int = Field(default=3, ge=1, le=10)
    # Never fetched. Project rule: no scraping of LinkedIn or Google Maps.
    blocked_domains: list[str] = [
        "linkedin.com", "google.com", "goo.gl", "facebook.com", "instagram.com", "x.com",
        "twitter.com",
    ]  # fmt: skip
    # Left out of web search results: directories and social media are not the company's own site.
    search_blocked_domains: list[str] = [
        "linkedin.com", "facebook.com", "instagram.com", "x.com", "youtube.com", "finder.fi",
        "asiakastieto.fi", "kauppalehti.fi", "fonecta.fi", "ytj.fi", "prh.fi", "proff.fi",
        "vainu.com", "rekisteritiedot.fi", "yritystele.fi", "taloussanomat.fi",
    ]  # fmt: skip


class LimitSettings(StrictModel):
    max_new_applications_per_day: int = Field(default=10, ge=1)


class ModelSettings(StrictModel):
    """Claude model per task."""

    channel: str = "claude-sonnet-5-5"
    research: str = "claude-sonnet-5-5"
    writing: str = "claude-sonnet-5-5"
    classification: str = "claude-haiku-5-5"


class PathSettings(StrictModel):
    """File locations. Relative paths are relative to the project root."""

    # validate_default: also run the validator below on the default values.
    model_config = ConfigDict(extra="forbid", validate_default=True)

    profile: Path = Path("config/profile.yaml")
    prompts_dir: Path = Path("config/prompts")
    pdf_dir: Path = Path("output/pdf")

    @field_validator("*")
    @classmethod
    def resolve_relative_to_project_root(cls, value: Path) -> Path:
        return value if value.is_absolute() else PROJECT_ROOT / value


class Settings(StrictModel):
    """Everything in config/settings.yaml. A missing section uses its defaults."""

    finder: FinderSettings = Field(default_factory=FinderSettings)
    channel: ChannelSettings = Field(default_factory=ChannelSettings)
    http: HttpSettings = Field(default_factory=HttpSettings)
    limits: LimitSettings = Field(default_factory=LimitSettings)
    models: ModelSettings = Field(default_factory=ModelSettings)
    paths: PathSettings = Field(default_factory=PathSettings)


class Secrets(BaseSettings):
    """Secrets from environment variables or the .env file.

    Field names map to variables case-insensitively: anthropic_api_key reads
    ANTHROPIC_API_KEY. SecretStr hides the value when printed or logged.
    """

    model_config = SettingsConfigDict(
        env_file=DEFAULT_ENV_FILE,
        env_file_encoding="utf-8",
        env_ignore_empty=True,  # "ANTHROPIC_API_KEY=" in .env counts as not set
        extra="ignore",  # other variables in .env are not our business
    )

    anthropic_api_key: SecretStr | None = None
    # Can contain a password (PostgreSQL / Supabase), so it lives here and not in settings.yaml.
    database_url: str = DEFAULT_DATABASE_URL


def load_settings(path: Path = DEFAULT_SETTINGS_PATH) -> Settings:
    """Read and validate settings.yaml. Raises a clear error for typos or bad values."""
    # Always give the encoding: Windows would otherwise use cp1252 and garble ä and ö.
    with path.open(encoding="utf-8") as file:
        data = yaml.safe_load(file) or {}
    return Settings.model_validate(data)


def load_secrets(env_file: Path | None = DEFAULT_ENV_FILE) -> Secrets:
    """Read secrets. env_file=None reads only real environment variables (used in tests)."""
    return Secrets(_env_file=env_file)
