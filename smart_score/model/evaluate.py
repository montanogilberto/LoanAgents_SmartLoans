"""Train on the older loans, test on the newer ones, and compare with the current rule.
The result is a report for a person: it never changes a policy by itself."""
from __future__ import annotations

from smart_score.model.dataset import Example, examples
from smart_score.model.logistic import Logistic

MIN_EXAMPLES = 300      # finished loans before a model is worth more than the rule
MIN_BAD = 30            # and enough bad outcomes to learn from
TEST_SHARE = 0.25
PTI_BANDS = (0.10, 0.15, 0.20, 0.25, 0.30, 0.35, 0.40, 0.50)


def auc(scores: list[float], ys: list[int]) -> float | None:
    """Probability a bad loan scores above a good one (ties count half)."""
    pos = [s for s, y in zip(scores, ys) if y == 1]
    neg = [s for s, y in zip(scores, ys) if y == 0]
    if not pos or not neg:
        return None
    wins = sum(1.0 if p > n else 0.5 if p == n else 0.0 for p in pos for n in neg)
    return round(wins / (len(pos) * len(neg)), 4)


def brier(scores: list[float], ys: list[int]) -> float:
    return round(sum((s - y) ** 2 for s, y in zip(scores, ys)) / len(ys), 4)


def bad_rate_by_pti(data: list[Example]) -> list[dict]:
    """Observed bad rate per payment-to-income band (loans with income only)."""
    out, low = [], 0.0
    for high in (*PTI_BANDS, float("inf")):
        band = [e for e in data if not e.x["paymentToIncomeMissing"] and low <= e.x["paymentToIncome"] < high]
        out.append({"from": low, "to": None if high == float("inf") else high, "loans": len(band),
                    "badRate": round(sum(e.y for e in band) / len(band), 4) if band else None})
        low = high
    return out


def suggest_cap_ratio(bands: list[dict], target_bad_rate: float, min_loans: int = 20) -> float | None:
    """The highest payment-to-income band edge where every band up to it stays under the target."""
    ok = None
    for b in bands:
        if b["to"] is None or b["loans"] < min_loans or b["badRate"] is None:
            break
        if b["badRate"] > target_bad_rate:
            break
        ok = b["to"]
    return ok


def run(rows: list[dict], target_bad_rate: float = 0.10) -> dict:
    data = examples(rows)
    bad = sum(e.y for e in data)
    report = {"examples": len(data), "bad": bad, "minExamples": MIN_EXAMPLES, "minBad": MIN_BAD}
    if len(data) < MIN_EXAMPLES or bad < MIN_BAD:
        return {**report, "status": "NOT_ENOUGH_DATA",
                "message": f"Se necesitan {MIN_EXAMPLES} préstamos terminados y {MIN_BAD} con mal resultado; "
                           f"hay {len(data)} y {bad}. Sigue usando la regla."}

    cut = int(len(data) * (1 - TEST_SHARE))
    train, test = data[:cut], data[cut:]
    model = Logistic().fit([e.x for e in train], [e.y for e in train])
    ys = [e.y for e in test]
    model_scores = [model.predict(e.x) for e in test]
    # Baseline: the current rule, read as "the higher the payment vs capacity, the riskier".
    rule_scores = [e.x["paymentToCapacity"] if not e.x["paymentToCapacityMissing"] else 1.0 for e in test]
    bands = bad_rate_by_pti(data)
    return {
        **report, "status": "OK", "train": len(train), "test": len(test),
        "model": {"auc": auc(model_scores, ys), "brier": brier(model_scores, ys), "weights": model.weights()},
        "rule": {"auc": auc(rule_scores, ys)},
        "badRateByPaymentToIncome": bands,
        "suggestedCapRatio": suggest_cap_ratio(bands, target_bad_rate),
        "targetBadRate": target_bad_rate,
        "note": "Propuesta para revisión humana: un cambio de capRatio se publica como nueva versión de la política CAPACITY.",
    }
