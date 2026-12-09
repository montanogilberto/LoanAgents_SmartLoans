"""Debt read from a payslip's deduction lines. No Gemini."""
from datetime import date

import pytest

from proof_documents.payroll_debt import classify, payroll_debt
from proof_documents.review import review_payroll
from tests.test_proof_documents import INE, SLIP

LINES = [
    {"concept": "ISR", "amountMXN": 20.0, "kind": "TAX"},
    {"concept": "Cuota IMSS", "amountMXN": 5.0, "kind": "SOCIAL_SECURITY"},
    {"concept": "Crédito FONACOT", "amountMXN": 10.0, "kind": "OTHER"},
    {"concept": "Amortización INFONAVIT", "amountMXN": 5.0, "kind": "OTHER"},
]


@pytest.mark.parametrize("concept,agent_kind,kind", [
    ("CRÉDITO FONACOT", "OTHER", "PAYROLL_LOAN"),
    ("Desc. Infonavit", "OTHER", "HOUSING_LOAN"),
    ("Pensión alimenticia", "OTHER", "ALIMONY"),
    ("I.S.R. retenido", "OTHER", "TAX"),
    ("ISR", "OTHER", "TAX"),
    ("Cuota obrera IMSS", "TAX", "SOCIAL_SECURITY"),
    ("Fondo de ahorro", "OTHER", "SAVINGS"),
    ("Uniforme", "PAYROLL_LOAN", "PAYROLL_LOAN"),   # code doesn't know it: the agent's kind
    ("Uniforme", "INVENTED", "OTHER"),
])
def test_classify(concept, agent_kind, kind):
    assert classify(concept, agent_kind) == kind


def test_debt_from_lines_that_add_up():
    debt = payroll_debt(LINES, 40.0, (2, 1))
    assert debt["linesMatchTotal"] is True
    assert debt["debtPerPeriodMXN"] == 15.0
    assert debt["debtMonthlyMXN"] == 30.0
    assert [line["kind"] for line in debt["lines"]] == ["TAX", "SOCIAL_SECURITY", "PAYROLL_LOAN", "HOUSING_LOAN"]


def test_missing_line_gives_no_monthly_figure():
    debt = payroll_debt(LINES[:3], 40.0, (2, 1))
    assert debt["linesMatchTotal"] is False
    assert debt["debtPerPeriodMXN"] == 10.0 and debt["debtMonthlyMXN"] is None


def test_untrusted_frequency_gives_no_monthly_figure():
    assert payroll_debt(LINES, 40.0, None)["debtMonthlyMXN"] is None


def test_garbage_lines_are_skipped():
    debt = payroll_debt([{"concept": "X", "amountMXN": "abc"}, "nope", {"concept": "Y", "amountMXN": 0}], 0, (2, 1))
    assert debt == {"lines": [], "linesMatchTotal": False, "debtPerPeriodMXN": 0.0, "debtMonthlyMXN": None}


def test_review_payroll_returns_debt_without_changing_the_verdict():
    plain = review_payroll(SLIP, INE, date(2026, 11, 24), 90)
    with_lines = review_payroll({**SLIP, "deductionLines": LINES, "hireDate": "2020-01-15"}, INE, date(2026, 11, 24), 90)
    assert with_lines["verdict"] == plain["verdict"]
    assert with_lines["payrollDebt"]["debtMonthlyMXN"] == 30.0
    assert plain["payrollDebt"]["lines"] == []
