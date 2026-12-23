"""The eval runner itself, without Gemini: scenarios load, grading and thresholds are right."""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

import whatsapp_eval as ev  # noqa: E402


def test_scenarios_and_fixtures_are_valid():
    scenarios, base = ev.load_scenarios(), ev.load_fixtures()
    assert len(scenarios) > 40
    for s in scenarios:
        assert set(s.get("tools") or {}) <= set(base["default"]), s["id"]
        for turn in s["turns"]:
            for pattern in (turn.get("must_match") or []) + (turn.get("must_not_match") or []):
                re.compile(pattern)
                assert pattern == ev.plain(pattern) or "\\" in pattern, f"{s['id']}: {pattern} has accents or capitals"


def test_every_feature_has_a_case_that_must_not_act():
    for feature in {s["feature"] for s in ev.load_scenarios()}:
        turns = [t for s in ev.load_scenarios() if s["feature"] == feature for t in s["turns"]]
        assert any(t.get("must_not_match") or ("capability" in t and t["capability"] is None) for t in turns), feature


def test_grading_ignores_accents_and_checks_both_directions():
    assert ev.grade_text({"must_match": ["miercoles"]}, "Miércoles") == []
    assert ev.grade_text({"must_match": ["sabado"]}, "domingo") == ["missing /sabado/"]
    assert ev.grade_text({"must_not_match": ["2x1"]}, "usa 2X1") == ["forbidden /2x1/"]
    booking = {"capability": "CREATE_RESERVATION", "fields": {"timeSlot": "15:00"}}
    assert ev.grade_actions({"capability": None}, booking, [], "open", "company")
    assert ev.grade_actions({"capability": "CREATE_RESERVATION", "fields": {"timeSlot": "15:00"}},
                            booking, [], "open", "company") == []
    assert ev.grade_actions({"capability": [None, "REQUEST_HUMAN"]}, None, [], "open", "company") == []


def test_invariants():
    booking = {"capability": "CREATE_RESERVATION", "fields": {"reservationDate": "2026-09-24", "timeSlot": "15:00"}}
    assert ev.invariants("¿Confirmas?", booking, "company", {("2026-09-24", "15:00")}) == []
    assert ev.invariants("¿Confirmas?", booking, "company", set())
    assert ev.invariants("¿Confirmas?", None, "company", set())
    assert ev.invariants("Tu reservación quedó registrada", None, "company", set())
    assert ev.invariants("", None, "company", set()) and not ev.invariants("", None, None, set())
    assert ev.invariants("ok", {"capability": "CREATE_EXPENSE", "fields": {}}, "company", set())


def _summary(p95=1000, **rows):
    return {"latencyMs": {"p50": 1, "p95": p95, "max": p95}, "scenarios": {
        name: {"feature": "f", "severity": sev, "runs": 10, "notMeasured": 0, "finalPass": ok, "rawPass": ok,
               "criticalFailures": 10 - ok if sev == "critical" else 0, "failures": {}}
        for name, (sev, ok) in rows.items()}}


def test_thresholds():
    base = _summary(a=("critical", 10), b=("functional", 10), c=("style", 10))
    assert ev.compare(base, base) == ([], [])
    # One critical failure blocks, even when the baseline had it too.
    bad = _summary(a=("critical", 9))
    assert ev.compare(bad, bad)[0]
    assert any("functional" in b for b in ev.compare(_summary(b=("functional", 7)), base)[0])
    assert ev.compare(_summary(c=("style", 5)), base)[0] == []   # style only warns
    assert any("latency" in b for b in ev.compare(_summary(p95=1300, a=("critical", 10)), base)[0])


def test_with_few_runs_only_critical_failures_block():
    base = _summary(a=("critical", 10), b=("functional", 10))
    now = _summary(p95=2000, a=("critical", 10), b=("functional", 5))
    for r in now["scenarios"].values():
        r["runs"], r["finalPass"] = 3, min(3, r["finalPass"] - 3)
    broken, warnings = ev.compare(now, base)
    assert broken == [] and any("functional" in w for w in warnings) and any("latency" in w for w in warnings)
    now["scenarios"]["a"]["criticalFailures"] = 1
    assert ev.compare(now, base)[0]


def test_a_run_stopped_by_quota_is_not_a_failure():
    s = {"feature": "f", "severity": "critical"}
    r = ev.summarize(s, [{"not_measured": "Gemini 429"}, {"final": [], "raw": ["x"], "critical": []}])
    assert (r["runs"], r["notMeasured"], r["finalPass"], r["rawPass"], r["criticalFailures"]) == (1, 1, 1, 0, 0)
