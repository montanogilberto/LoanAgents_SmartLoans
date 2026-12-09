"""Debt already discounted from payroll, read from the payslip's deduction lines.

Code decides the kind from the printed concept; the agent's kind is only the fallback.
A proposal shown to the borrower, who confirms it — never a verified amount.
"""
from __future__ import annotations

import re
import unicodedata
from decimal import ROUND_FLOOR, Decimal

DEBT_KINDS = ("HOUSING_LOAN", "PAYROLL_LOAN", "ALIMONY")
KINDS = ("TAX", "SOCIAL_SECURITY", *DEBT_KINDS, "SAVINGS", "OTHER")
_TOLERANCE = Decimal("1.00")   # rounding on printed lines

# First match wins: "CUOTA IMSS" is social security, "CREDITO INFONAVIT" housing.
_KEYWORDS = (
    ("ALIMONY", r"PENSION ALIMENTICIA|ALIMENTOS"),
    ("HOUSING_LOAN", r"INFONAVIT|FOVISSSTE|VIVIENDA"),
    ("PAYROLL_LOAN", r"FONACOT|PRESTAMO|CREDITO|ABONO|COPPEL|ELEKTRA|FAMSA|BANCO|NOMINA ?CREDITO"),
    ("TAX", r"\bISR\b|IMPUESTO|SUBSIDIO"),
    ("SOCIAL_SECURITY", r"\bIMSS\b|ISSSTE|CUOTA OBRERA|SEGURO SOCIAL|\bSAR\b|CESANTIA|RETIRO"),
    ("SAVINGS", r"AHORRO"),
)


def _plain(text: str) -> str:
    text = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", text.upper().replace(".", "")).strip()   # "I.S.R." → "ISR"


def classify(concept: str, agent_kind: str = "") -> str:
    plain = _plain(concept)
    for kind, pattern in _KEYWORDS:
        if re.search(pattern, plain):
            return kind
    return agent_kind if agent_kind in KINDS else "OTHER"


def _money(value) -> Decimal | None:
    try:
        amount = Decimal(str(value))
    except Exception:  # noqa: BLE001 — anything unreadable is skipped
        return None
    return amount if amount > 0 else None


def payroll_debt(lines, printed_total: float, monthly_factor: tuple[int, int] | None) -> dict:
    """lines: the agent's deductionLines. monthly_factor: (num, den) when the pay frequency is trusted."""
    items = []
    for line in lines if isinstance(lines, list) else []:
        if not isinstance(line, dict):
            continue
        amount = _money(line.get("amountMXN"))
        if amount is None:
            continue
        concept = str(line.get("concept") or "")[:80]
        items.append({"concept": concept, "amountMXN": float(amount), "kind": classify(concept, str(line.get("kind") or ""))})

    lines_total = sum((Decimal(str(i["amountMXN"])) for i in items), Decimal(0))
    total = _money(printed_total)
    matches = bool(items) and total is not None and abs(lines_total - total) <= _TOLERANCE
    per_period = sum((Decimal(str(i["amountMXN"])) for i in items if i["kind"] in DEBT_KINDS), Decimal(0))
    monthly = None
    if monthly_factor and matches:
        num, den = monthly_factor
        monthly = float((per_period * num / den).quantize(Decimal("0.01"), rounding=ROUND_FLOOR))
    return {
        "lines": items,
        # Lines that don't add up to the printed total: one may be missing, so no monthly figure.
        "linesMatchTotal": matches,
        "debtPerPeriodMXN": float(per_period),
        "debtMonthlyMXN": monthly,
    }
