"""Append-only audit table.

Two independent locks keep it append-only:
1. Privileges: ``app`` gets SELECT on the table and INSERT on the caller-supplied
   columns only. No UPDATE, DELETE or TRUNCATE, and it cannot set ``id`` or
   ``recorded_at``.
2. Triggers: UPDATE, DELETE and TRUNCATE raise for every role, including
   ``owner``, so a mistake in a later migration or a manual session cannot
   rewrite history without first dropping the trigger.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-09
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE trading.audit_event (
            id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            event_id        uuid        NOT NULL UNIQUE,
            occurred_at     timestamptz NOT NULL,
            recorded_at     timestamptz NOT NULL DEFAULT now(),
            event_type      text        NOT NULL CHECK (event_type ~ '^[a-z_]+\\.[a-z_]+$'),
            actor           text        NOT NULL CHECK (actor <> '' AND length(actor) <= 100),
            correlation_id  uuid        NOT NULL,
            payload         jsonb       NOT NULL CHECK (jsonb_typeof(payload) = 'object')
        )
        """
    )
    op.execute(
        "CREATE INDEX audit_event_correlation_idx ON trading.audit_event (correlation_id, id)"
    )

    # Replace the schema defaults (SELECT, INSERT) with narrower grants.
    op.execute("REVOKE ALL ON trading.audit_event FROM app")
    op.execute("GRANT SELECT ON trading.audit_event TO app")
    op.execute(
        "GRANT INSERT (event_id, occurred_at, event_type, actor, correlation_id, payload) "
        "ON trading.audit_event TO app"
    )

    op.execute(
        """
        CREATE FUNCTION trading.audit_event_reject_mutation() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'audit_event is append-only: % is not allowed', TG_OP
                USING ERRCODE = 'insufficient_privilege';
        END
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION trading.audit_event_reject_mutation() FROM PUBLIC")
    op.execute(
        "CREATE TRIGGER audit_event_no_update_delete BEFORE UPDATE OR DELETE "
        "ON trading.audit_event FOR EACH ROW "
        "EXECUTE FUNCTION trading.audit_event_reject_mutation()"
    )
    op.execute(
        "CREATE TRIGGER audit_event_no_truncate BEFORE TRUNCATE "
        "ON trading.audit_event FOR EACH STATEMENT "
        "EXECUTE FUNCTION trading.audit_event_reject_mutation()"
    )


def downgrade() -> None:
    # Destroys the audit trail. Only for local development databases.
    op.execute("DROP TABLE trading.audit_event")
    op.execute("DROP FUNCTION trading.audit_event_reject_mutation()")
