"""Deterministic, pure risk engine. No I/O. Fails closed."""

from tradeplat.risk.engine import CHECKS, KILL_SWITCH_CHECKS, RiskAssessment, assess
from tradeplat.risk.inputs import RiskInputs, RiskState
from tradeplat.risk.limits import PAPER_LIMITS, RiskLimits

__all__ = [
    "CHECKS",
    "KILL_SWITCH_CHECKS",
    "PAPER_LIMITS",
    "RiskAssessment",
    "RiskInputs",
    "RiskLimits",
    "RiskState",
    "assess",
]
