"""Runtime database access (SQLAlchemy Core) as the ``app`` role."""

from __future__ import annotations

from functools import lru_cache

from sqlalchemy import Engine, create_engine, text

from tradeplat.config import get_settings

CONNECT_TIMEOUT_SECONDS = 3


def make_engine(url: str) -> Engine:
    return create_engine(
        url,
        pool_pre_ping=True,
        connect_args={"connect_timeout": CONNECT_TIMEOUT_SECONDS},
        hide_parameters=True,
    )


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    url = get_settings().DATABASE_URL
    if url is None:
        raise RuntimeError("DATABASE_URL is not set (app role DSN).")
    return make_engine(url.get_secret_value())


def ping(engine: Engine) -> None:
    """Raise if the database is unreachable."""
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))
