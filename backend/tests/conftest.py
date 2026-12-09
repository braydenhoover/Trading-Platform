from __future__ import annotations

import os

import pytest


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Integration tests need a live Postgres (docker compose up db).

    Without DATABASE_URL and MIGRATIONS_DATABASE_URL they skip locally, but if
    REQUIRE_INTEGRATION=1 (set in CI) a missing database is a failure: a
    skipped guard is not a guard.
    """
    have_db = bool(os.environ.get("DATABASE_URL") and os.environ.get("MIGRATIONS_DATABASE_URL"))
    if have_db:
        return
    if os.environ.get("REQUIRE_INTEGRATION") == "1":
        raise pytest.UsageError(
            "REQUIRE_INTEGRATION=1 but DATABASE_URL / MIGRATIONS_DATABASE_URL are not set"
        )
    skip = pytest.mark.skip(reason="no database configured; run `docker compose up -d db`")
    for item in items:
        if "integration" in item.keywords:
            item.add_marker(skip)
