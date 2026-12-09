"""Index audit events by type, for kill-switch and submit-failure lookups (Phase 4).

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-09
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE INDEX audit_event_type_idx ON trading.audit_event (event_type, id)")


def downgrade() -> None:
    op.execute("DROP INDEX trading.audit_event_type_idx")
