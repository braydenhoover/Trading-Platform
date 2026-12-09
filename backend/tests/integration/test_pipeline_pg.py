"""Phase 4: the pipeline on Postgres writes one complete, ordered story per order."""

from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy import Engine

from tests.harness import Clock, arm, make_broker, proposal
from tradeplat.audit import read_events
from tradeplat.domain import AuditEventType
from tradeplat.execution.ledger import PostgresLedger
from tradeplat.execution.pipeline import handle_proposal

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("migrated")]


def test_order_story_on_postgres(app_engine: Engine) -> None:
    clock = Clock()
    broker = make_broker(clock)
    ledger = PostgresLedger(app_engine, namespace=uuid4())
    arm(ledger, clock)
    p = proposal(clock)
    result = handle_proposal(ledger, broker, p, clock=clock)
    assert result.outcome == "submitted"
    with app_engine.connect() as conn:
        story = read_events(conn, p.proposal_id)
    assert [r.event.event_type for r in story] == [
        AuditEventType.PROPOSAL_RECEIVED,
        AuditEventType.RISK_DECIDED,
        AuditEventType.ORDER_SUBMITTED,
    ]
