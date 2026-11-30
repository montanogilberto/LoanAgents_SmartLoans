"""Request/response models for routes_/smart_score.py."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator

from agents.smart_score import smart_score_agent


AGENT_VERSION = "1"


MAX_MXN = 100_000_000


_Amount = Field(default=None, ge=0, le=MAX_MXN)


class CapacityRequest(BaseModel):
    # The published policy version the backend read capRatio from (PRD AC9: no version, no result).
    policyVersion: str = Field(min_length=1, max_length=64)
    capRatio: float = Field(gt=0, le=1)
    verifiedMonthlyIncome: float | None = _Amount
    declaredMonthlyIncome: float | None = _Amount
    essentialExpensesMonthly: float | None = _Amount
    debtPaymentsMonthly: float | None = _Amount
    requestedInstallment: float | None = Field(default=None, gt=0, le=MAX_MXN)
    loanFrequency: Literal["WEEKLY", "FOURTEEN_DAYS", "SEMI_MONTHLY", "MONTHLY"] | None = None
    explain: bool = True

    @model_validator(mode="after")
    def _installment_needs_frequency(self):
        if self.requestedInstallment is not None and self.loanFrequency is None:
            raise ValueError("requestedInstallment needs loanFrequency")
        return self


class Factor(BaseModel):
    code: str
    result: str          # PASS | REVIEW | FAIL | UNKNOWN
    rule: str
    value: float | None
    reason: str


class Capacity(BaseModel):
    availableMonthly: float
    maxInstallmentMonthly: float
    maxInstallmentByFrequency: dict[str, float]


class CapacityResponse(BaseModel):
    level: str           # OK | REVIEW | INCOMPLETE | STRONG_ALERT | HIGH_ALERT — information, never a decision
    factors: list[Factor]
    capacity: Capacity | None
    explanation: str     # "" when not asked for or the agent failed: the rule result stands alone
    mode: str = "SHADOW"
    policyVersion: str
    rulesVersion: str
    inputsHash: str
    agentName: str = smart_score_agent.name
    agentVersion: str = AGENT_VERSION
