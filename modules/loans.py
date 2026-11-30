"""Loan rules decided in code, not by the model."""


NEAR_LIMIT_SHARE = 0.8   # same cutoff as the app's traffic light (smartloans requestCoverage.ts)


def _traffic_light(credit_score: dict, available: dict, amount: float, requested_rate: float,
                   risk: dict, rec: dict) -> tuple[dict, dict]:
    """Code, not prompt (user 2026-11-29): the verdict follows the app's traffic light.
    - High only with bad history in the app (late payments or defaults). Then the LLM's own terms stand.
    - Otherwise Low when the amount fits within 80 % of the available credit, else Medium. Never High,
      and never a rate above the one the borrower asked for: no history is not bad history.
    A score that can't be read leaves the LLM's output untouched."""
    if not (isinstance(credit_score, dict) and credit_score.get("score")):
        return risk, rec
    risk, rec = dict(risk), dict(rec)
    inputs = credit_score.get("inputs") or {}
    defaults, late = int(inputs.get("defaults") or 0), int(inputs.get("latePayments") or 0)
    if credit_score.get("isNewBorrower"):
        risk["label"] = credit_score.get("label") or "Nuevo"
    if defaults > 0 or late > 0:
        risk["riskTier"] = "High"
        return risk, rec
    line = available.get("availableCredit") if isinstance(available, dict) else None
    eligible = bool(((available or {}).get("breakdown") or {}).get("kycEligible", True))
    fits = isinstance(line, (int, float)) and eligible and amount <= float(line) * NEAR_LIMIT_SHARE
    tier = "Low" if fits else "Medium"
    if risk.get("riskTier") != tier:
        risk["riskTier"] = tier
        risk["reasoning"] = (
            f"Sin pagos tardíos ni incumplimientos; el monto cabe en su crédito disponible (${float(line):,.0f})."
            if fits else
            "Sin pagos tardíos ni incumplimientos, pero el monto usa casi todo su crédito disponible o no se pudo leer: "
            "valida el riesgo antes de aprobar.")
    raised = False
    for d, key in ((risk, "recommendedRate"), (rec, "suggestedRate")):
        try:
            if d.get(key) is None or float(d[key]) > requested_rate:
                raised = raised or (key == "suggestedRate" and d.get(key) is not None)
                d[key] = requested_rate
        except (TypeError, ValueError):
            d[key] = requested_rate
    if raised:
        rec["rationale"] = "Se respeta la tasa que pidió: no tiene historial negativo en la plataforma."
    return risk, rec
