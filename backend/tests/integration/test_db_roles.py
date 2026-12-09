"""P0-4 guard tests: migrations run as owner; the app role cannot create tables."""

from __future__ import annotations

import os
import secrets
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Connection, Engine, create_engine, text
from sqlalchemy.exc import ProgrammingError

pytestmark = pytest.mark.integration

BACKEND = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def app_engine() -> Iterator[Engine]:
    engine = create_engine(os.environ["DATABASE_URL"])
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def owner_engine() -> Iterator[Engine]:
    engine = create_engine(os.environ["MIGRATIONS_DATABASE_URL"])
    yield engine
    engine.dispose()


def _current_user(conn: Connection) -> str:
    return str(conn.execute(text("SELECT current_user")).scalar_one())


def _table_name() -> str:
    return f"guard_{secrets.token_hex(4)}"


def test_roles_are_who_we_think(app_engine: Engine, owner_engine: Engine) -> None:
    with app_engine.connect() as conn:
        assert _current_user(conn) == "app"
    with owner_engine.connect() as conn:
        assert _current_user(conn) == "owner"


def test_neither_role_is_privileged(owner_engine: Engine) -> None:
    with owner_engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT rolname, rolsuper, rolcreatedb, rolcreaterole, rolbypassrls "
                "FROM pg_roles WHERE rolname IN ('app', 'owner')"
            )
        ).all()
    assert {r.rolname for r in rows} == {"app", "owner"}
    for r in rows:
        assert not r.rolsuper, r
        assert not r.rolcreatedb, r
        assert not r.rolcreaterole, r
        assert not r.rolbypassrls, r


def test_alembic_upgrade_runs_as_owner(owner_engine: Engine) -> None:
    env = {**os.environ, "TRADING_MODE": "paper"}
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=BACKEND,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    with owner_engine.connect() as conn:
        version = conn.execute(text("SELECT version_num FROM trading.alembic_version")).scalar()
    assert version is not None


@pytest.mark.parametrize("schema", ["trading", "public"])
def test_app_cannot_create_tables(app_engine: Engine, schema: str) -> None:
    with app_engine.connect() as conn, pytest.raises(ProgrammingError, match="permission denied"):
        conn.execute(text(f"CREATE TABLE {schema}.{_table_name()} (id int)"))


def test_app_cannot_create_schema(app_engine: Engine) -> None:
    with app_engine.connect() as conn, pytest.raises(ProgrammingError, match="permission denied"):
        conn.execute(text(f"CREATE SCHEMA {_table_name()}"))


def test_app_defaults_to_read_and_append_only(app_engine: Engine, owner_engine: Engine) -> None:
    """Owner-created tables give app SELECT and INSERT, never UPDATE/DELETE/DDL."""
    name = _table_name()
    with owner_engine.begin() as conn:
        conn.execute(text(f"CREATE TABLE trading.{name} (id int)"))
    try:
        with app_engine.begin() as conn:
            conn.execute(text(f"INSERT INTO trading.{name} VALUES (1)"))
            assert conn.execute(text(f"SELECT count(*) FROM trading.{name}")).scalar_one() == 1
        for stmt in (
            f"UPDATE trading.{name} SET id = 2",
            f"DELETE FROM trading.{name}",
            f"TRUNCATE trading.{name}",
            f"DROP TABLE trading.{name}",
            f"ALTER TABLE trading.{name} ADD COLUMN x int",
        ):
            with app_engine.connect() as conn, pytest.raises(ProgrammingError):
                conn.execute(text(stmt))
    finally:
        with owner_engine.begin() as conn:
            conn.execute(text(f"DROP TABLE IF EXISTS trading.{name}"))
