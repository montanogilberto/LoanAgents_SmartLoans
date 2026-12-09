"""Offline capacity model on synthetic loans (no real data, no Gemini)."""
import random

from smart_score.model.dataset import examples, features, label
from smart_score.model.evaluate import auc, run, suggest_cap_ratio


def _rows(n: int, seed: int = 7) -> list[dict]:
    """Bad outcomes become likely as the payment takes a bigger share of the income."""
    rng = random.Random(seed)
    rows = []
    for i in range(n):
        income = rng.uniform(8000, 60000)
        pti = rng.uniform(5, 60)
        bad = rng.random() < (0.03 if pti < 25 else 0.12 if pti < 35 else 0.45)
        rows.append({
            "loanId": i + 1, "snapshotAt": f"2027-{1 + i * 12 // n:02d}-{1 + i % 28:02d}T00:00:00Z",
            "verifiedMonthlyIncomeMXN": income, "paymentToIncomePct": pti, "paymentToCapacityPct": pti * 3,
            "termMonths": rng.choice([3, 6, 12]), "paymentFrequency": rng.choice(["SEMI_MONTHLY", "MONTHLY"]),
            "priorLoansPaid": rng.randint(0, 3), "priorLatePayments": 0, "profilePoints": 60,
            "isClosed": True, "defaulted": bad, "maxDaysLate": 95 if bad else 0, "installmentsDue": 6,
        })
    return rows


def test_label():
    assert label({"defaulted": True}) == 1
    assert label({"maxDaysLate": 31, "isClosed": True}) == 1
    assert label({"maxDaysLate": 10, "isClosed": True}) == 0
    assert label({"installmentsDue": 3}) == 0
    assert label({"installmentsDue": 1}) is None          # too early to tell


def test_missing_values_are_flagged_not_guessed():
    x = features({"paymentFrequency": "WEEKLY"})
    assert x["incomeVerified"] == 0 and x["paymentToIncomeMissing"] == 1 and x["paymentToCapacityMissing"] == 1
    assert x["freqWeekly"] == 1 and x["freqSemiMonthly"] == 0


def test_examples_are_in_time_order_and_skip_unknown():
    rows = [{"loanId": 2, "snapshotAt": "2027-02", "isClosed": True}, {"loanId": 1, "snapshotAt": "2027-01", "isClosed": True},
            {"loanId": 3, "snapshotAt": "2027-03", "installmentsDue": 0}]
    assert [e.loan_id for e in examples(rows)] == [1, 2]


def test_auc():
    assert auc([0.9, 0.8, 0.2, 0.1], [1, 1, 0, 0]) == 1.0
    assert auc([0.5, 0.5], [1, 0]) == 0.5
    assert auc([0.5], [1]) is None


def test_refuses_to_train_without_enough_data():
    report = run(_rows(120))
    assert report["status"] == "NOT_ENOUGH_DATA"
    assert "Sigue usando la regla" in report["message"]


def test_learns_that_payment_to_income_drives_risk():
    report = run(_rows(900))
    assert report["status"] == "OK"
    assert report["model"]["auc"] > 0.7
    top = [w["feature"] for w in report["model"]["weights"][:3]]
    assert "paymentToIncome" in top or "paymentToCapacity" in top
    assert report["suggestedCapRatio"] in (0.2, 0.25)       # risk jumps above 25 %


def test_suggestion_needs_enough_loans_per_band():
    bands = [{"from": 0, "to": 0.1, "loans": 50, "badRate": 0.02}, {"from": 0.1, "to": 0.2, "loans": 5, "badRate": 0.0}]
    assert suggest_cap_ratio(bands, 0.10) == 0.1
