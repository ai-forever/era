"""Alembic environment for Era's `core` schema (the main knowledge/memory store).

The target schema name is resolved at runtime, not hard-coded, because each
Era profile gets its own Postgres schema (mirroring the old `era-<profile>.db`
file-per-profile layout). Pass it either via `-x schema=<name>` on the CLI or
let it default to the value of ERA_PG_SCHEMA (set by `era.storage.pg_schema`
when migrations are run programmatically on first connect).
"""

from __future__ import annotations

import os

from alembic import context
from sqlalchemy import URL, create_engine, text

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))  # .../src
from era.storage import pg as era_pg  # noqa: E402

config = context.config


def _schema_name() -> str:
    args = context.get_x_argument(as_dictionary=True)
    return args.get("schema") or os.environ.get("ERA_PG_SCHEMA") or "core"


def _sqlalchemy_url() -> URL:
    settings = era_pg.settings_from_env()
    return URL.create(
        "postgresql+psycopg",
        username=settings["user"],
        password=settings["password"],
        host=settings["host"],
        port=settings["port"],
        database=settings["dbname"],
        query={"sslmode": settings["sslmode"], "connect_timeout": str(settings["connect_timeout"])},
    )


def run_migrations_offline() -> None:
    """Emit migration SQL to the configured output without a live database connection."""
    schema = _schema_name()
    context.configure(
        url=_sqlalchemy_url(),
        target_metadata=None,
        literal_binds=True,
        version_table_schema=schema,
        include_schemas=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Create the target schema if needed and run pending migrations against it."""
    schema = _schema_name()
    engine = create_engine(_sqlalchemy_url())
    with engine.connect() as connection:
        connection.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{schema}"'))
        connection.commit()
        context.configure(
            connection=connection,
            target_metadata=None,
            version_table_schema=schema,
            include_schemas=True,
            compare_type=False,
        )
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
