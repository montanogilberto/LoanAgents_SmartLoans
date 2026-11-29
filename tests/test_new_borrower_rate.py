"""The analysis follows the app's traffic light (user 2026-11-29): High only with bad history in the
app (late payments or defaults); otherwise Low/Medium by available credit, never a rate premium."""
import main

NEW = {"score": 412, "label": "Nuevo", "isNewBorrower": True,
       "inputs": {"totalPayments": 0, "defaults": 0, "latePayments": 0, "activeLoans": 1}}
LINE = lambda n: {"availableCredit": n, "breakdown": {"kycEligible": True}}  # noqa: E731


def test_new_borrower_with_room_is_low_and_keeps_their_rate():
    risk, rec = main._traffic_light(
        NEW, LINE(9500), 500, 12.0,
        {"riskTier": "High", "recommendedRate": 15.0, "label": "Bajo", "reasoning": "riesgo elevado"},
        {"suggestedRate": 15.0, "suggestedAmount": 500, "rationale": "15% tiene mayor probabilidad"})
    assert (risk["riskTier"], risk["recommendedRate"], risk["label"]) == ("Low", 12.0, "Nuevo")
    assert "Sin pagos tardíos" in risk["reasoning"]
    assert rec["suggestedRate"] == 12.0 and rec["suggestedAmount"] == 500
    assert "Se respeta la tasa" in rec["rationale"]


def test_near_or_over_the_limit_is_medium_never_high():
    risk, _ = main._traffic_light(NEW, LINE(1000), 1000, 12.0, {"riskTier": "High"}, {})
    assert risk["riskTier"] == "Medium"
    risk, _ = main._traffic_light(NEW, {}, 500, 12.0, {"riskTier": "High"}, {})
    assert risk["riskTier"] == "Medium"   # capacity unknown → validate, not high


def test_bad_history_is_high_and_the_llm_terms_stand():
    bad = {**NEW, "isNewBorrower": False, "inputs": {"defaults": 1, "latePayments": 0}}
    risk, rec = main._traffic_light(bad, LINE(9500), 2000, 12.0,
                                    {"riskTier": "Medium", "recommendedRate": 15.0}, {"suggestedRate": 15.0})
    assert (risk["riskTier"], risk["recommendedRate"], rec["suggestedRate"]) == ("High", 15.0, 15.0)
    late = {**bad, "inputs": {"defaults": 0, "latePayments": 2}}
    assert main._traffic_light(late, LINE(9500), 500, 12.0, {}, {})[0]["riskTier"] == "High"


def test_lower_rate_is_kept_and_its_rationale_untouched():
    risk, rec = main._traffic_light(NEW, LINE(9500), 500, 12.0, {"riskTier": "Low", "recommendedRate": 10.0},
                                    {"suggestedRate": 11.0, "rationale": "propia"})
    assert (risk["recommendedRate"], rec["suggestedRate"], rec["rationale"]) == (10.0, 11.0, "propia")


def test_no_score_is_untouched():
    risk, rec = main._traffic_light({}, {}, 500, 10.0, {"riskTier": "Unknown"}, {})
    assert risk == {"riskTier": "Unknown"} and rec == {}


def test_cached_score_breakdown_string_is_flattened(monkeypatch):
    import json
    from tools import backend_api
    monkeypatch.setattr(backend_api, "_post", lambda *_: {"creditScore": {
        "score": 597, "label": "Nuevo", "computedAt": "x",
        "breakdown": json.dumps({"isNewBorrower": True, "inputs": {"defaults": 0}})}})
    s = backend_api.get_credit_score(7, 1)
    assert s["isNewBorrower"] is True and s["inputs"] == {"defaults": 0} and "breakdown" not in s
