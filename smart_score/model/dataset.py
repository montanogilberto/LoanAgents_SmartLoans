"""Rows from the backend's loanRiskSnapshots `dataset` action → features and a label.

Offline only (scripts/train_capacity_model.py); never imported by the API. The rows carry ids
and numbers only. A loan counts once it is closed, defaulted, or has enough installments due.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

BAD_DAYS_LATE = 30            # label: defaulted or a payment more than 30 days late
MIN_DUE_FOR_OPEN = 3          # an open loan counts once this many installments are due
FREQUENCIES = ("WEEKLY", "FOURTEEN_DAYS", "SEMI_MONTHLY", "MONTHLY")


def _num(row: dict, key: str) -> float | None:
    v = row.get(key)
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _ratio(a: float | None, b: float | None) -> float | None:
    return a / b if a is not None and b else None


def label(row: dict) -> int | None:
    """1 = bad outcome, 0 = good, None = too early to tell."""
    if row.get("defaulted") in (True, 1, "1", "true"):
        return 1
    if (_num(row, "maxDaysLate") or 0) > BAD_DAYS_LATE:
        return 1
    closed = row.get("isClosed") in (True, 1, "1", "true")
    if closed or (_num(row, "installmentsDue") or 0) >= MIN_DUE_FOR_OPEN:
        return 0
    return None


def features(row: dict) -> dict[str, float]:
    """Named, interpretable features. A missing value is a 0 plus its own 'missing' flag, never a guess."""
    income = _num(row, "verifiedMonthlyIncomeMXN")
    pti = _num(row, "paymentToIncomePct")
    ptc = _num(row, "paymentToCapacityPct")
    out = {
        "incomeVerified": 1.0 if income else 0.0,
        "logIncome": math.log1p(income) if income else 0.0,
        "paymentToIncome": (pti or 0.0) / 100,
        "paymentToIncomeMissing": 0.0 if pti is not None else 1.0,
        "paymentToCapacity": min((ptc or 0.0) / 100, 5.0),
        "paymentToCapacityMissing": 0.0 if ptc is not None else 1.0,
        "payrollDebtToIncome": _ratio(_num(row, "payrollDebtMonthlyMXN"), income) or 0.0,
        "declaredDebtToIncome": _ratio(_num(row, "declaredDebtMonthlyMXN"), income) or 0.0,
        "expensesToIncome": _ratio(_num(row, "declaredExpensesMonthlyMXN"), income) or 0.0,
        "termMonths": _num(row, "termMonths") or 0.0,
        "priorLoansPaid": _num(row, "priorLoansPaid") or 0.0,
        "priorLatePayments": _num(row, "priorLatePayments") or 0.0,
        "profilePoints": _num(row, "profilePoints") or 0.0,
    }
    for f in FREQUENCIES[:-1]:                       # MONTHLY is the baseline
        out[f"freq{f.title().replace('_', '')}"] = 1.0 if row.get("paymentFrequency") == f else 0.0
    return out


@dataclass
class Example:
    loan_id: int
    snapshot_at: str
    x: dict[str, float]
    y: int


def examples(rows: list[dict]) -> list[Example]:
    """Labelled examples, oldest first (the split is by time, never random)."""
    out = []
    for row in rows:
        y = label(row)
        if y is not None:
            out.append(Example(int(row.get("loanId") or 0), str(row.get("snapshotAt") or ""), features(row), y))
    return sorted(out, key=lambda e: e.snapshot_at)
