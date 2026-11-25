"""Database connection and schema creation.

Only this module knows how to connect. Moving from SQLite to PostgreSQL
(e.g. Supabase) later means changing DATABASE_URL in .env, nothing else.
"""

from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event, inspect, make_url
from sqlalchemy.schema import CreateIndex, CreateTable

from hakemusagentti.models import Base


def make_engine(database_url: str) -> Engine:
    """Create an engine. It does not connect (or create a file) until first used."""
    engine = create_engine(database_url)
    if engine.dialect.name == "sqlite":
        event.listen(engine, "connect", _enable_sqlite_foreign_keys)
    return engine


def _enable_sqlite_foreign_keys(dbapi_connection: Any, _connection_record: Any) -> None:
    # SQLite ignores foreign keys unless this is switched on for every connection.
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


def display_url(database_url: str) -> str:
    """Connection string that is safe to print: a password is masked."""
    return make_url(database_url).render_as_string(hide_password=True)


def is_initialized(engine: Engine) -> bool:
    """True if all tables exist. Never creates a missing SQLite file."""
    database = engine.url.database
    if engine.dialect.name == "sqlite" and database and database != ":memory:":
        if not Path(database).exists():
            return False
    return set(Base.metadata.tables) <= set(inspect(engine).get_table_names())


def init_db(engine: Engine) -> tuple[list[str], list[str]]:
    """Create the missing tables. Existing tables and their data are kept.

    Returns (created, already_existing) table names. Note: an existing table
    is not altered, so a new column needs a migration (or a fresh database).
    """
    database = engine.url.database
    if engine.dialect.name == "sqlite" and database and database != ":memory:":
        Path(database).parent.mkdir(parents=True, exist_ok=True)

    existing = set(inspect(engine).get_table_names())
    Base.metadata.create_all(engine)
    tables = sorted(Base.metadata.tables)
    created = [name for name in tables if name not in existing]
    already_existing = [name for name in tables if name in existing]
    return created, already_existing


def schema_sql(engine: Engine) -> list[str]:
    """The CREATE statements that init_db would run, rendered without connecting."""
    statements = []
    for table in Base.metadata.sorted_tables:  # sorted so that referenced tables come first
        statements.append(str(CreateTable(table).compile(dialect=engine.dialect)).strip())
        for index in sorted(table.indexes, key=lambda index: index.name or ""):
            statements.append(str(CreateIndex(index).compile(dialect=engine.dialect)).strip())
    return statements
