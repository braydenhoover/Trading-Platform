"""Primitive value types shared by the order path.

Rules (CLAUDE.md):
- Money and quantities are ``Decimal``. Floats are rejected at the boundary, not
  converted, so a float can never silently enter the order path.
- Timestamps must be timezone-aware and are normalised to UTC.
- This module is pure: no I/O, no clock reads.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any

from pydantic import AfterValidator, AwareDatetime, BaseModel, BeforeValidator, ConfigDict, Field
from pydantic import StringConstraints as Str


class DomainModel(BaseModel):
    """Base for domain values: immutable, no unknown fields."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


def _reject_float(value: Any) -> Any:
    # bool is an int subclass; True is not a quantity either.
    if isinstance(value, float | bool):
        raise ValueError("floats are not allowed for money or quantities; pass Decimal or str")
    return value


def _require_finite(value: Decimal) -> Decimal:
    if not value.is_finite():
        raise ValueError("must be a finite number")
    return value


def _to_utc(value: datetime) -> datetime:
    return value.astimezone(UTC)


# A finite Decimal that never came from a float.
Dec = Annotated[Decimal, BeforeValidator(_reject_float), AfterValidator(_require_finite)]
PositiveDecimal = Annotated[Dec, Field(gt=0)]
NonNegativeDecimal = Annotated[Dec, Field(ge=0)]

UtcDatetime = Annotated[AwareDatetime, AfterValidator(_to_utc)]

# US equity ticker, e.g. AAPL or BRK.B. The tradable universe is a RISK_POLICY
# decision; this only rejects malformed input.
Symbol = Annotated[str, Str(pattern=r"^[A-Z][A-Z0-9]{0,9}(\.[A-Z0-9]{1,3})?$")]

# Who or what acted: "operator", "risk_engine", "strategy:<name>",
# "broker:alpaca_paper", "reconciler". Lowercase, no free text.
Actor = Annotated[str, Str(pattern=r"^[a-z][a-z0-9_]*(:[a-z0-9][a-z0-9_.-]*)?$", max_length=100)]

ShortText = Annotated[str, Str(max_length=2000)]


class Side(StrEnum):
    BUY = "buy"
    SELL = "sell"
