"""Shared test setup. pytest loads this file automatically."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from hakemusagentti.db import init_db, make_engine


@pytest.fixture(autouse=True)
def db_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Runs for every test: a temporary database file and a fake API key.

    Environment variables win over the .env file, so the tests never touch
    your real database or real API keys, even when a real .env exists.
    """
    path = tmp_path / "test.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{path.as_posix()}")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")
    return path


@pytest.fixture
def engine(db_path: Path) -> Iterator[Engine]:
    """A database with all tables created."""
    engine = make_engine(f"sqlite:///{db_path.as_posix()}")
    init_db(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with Session(engine) as session:
        yield session
