"""Baseline: empty schema.

Roles, the ``trading`` schema, default privileges and the timescaledb
extension are created by docker/postgres/init-roles.sh (they need superuser).
This revision only establishes Alembic's version table in ``trading``.

Revision ID: 0001
Revises:
Create Date: 2026-12-09
"""

from collections.abc import Sequence

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
