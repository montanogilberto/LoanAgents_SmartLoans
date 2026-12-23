"""Conversation evals of the WhatsApp company and campaign agents (docs/whatsapp-agents-structure.md §4.1).

Real Gemini, everything else fixed: the tools answer from evals/whatsapp/_fixtures.yaml, "today" is
Wednesday 2026-09-23 10:00 and the backend can't be reached. Every phone is invented.

    python scripts/whatsapp_eval.py                          smoke: critical scenarios, 3 runs
    python scripts/whatsapp_eval.py --feature promotions     smoke + that feature
    python scripts/whatsapp_eval.py --all --runs 3           every scenario, 3 runs
    python scripts/whatsapp_eval.py --full                   critical 20 runs, the rest 10
    ... --compare          compare with baseline.json; exit 1 when a threshold is broken
    ... --save-baseline    write baseline.json
    ... --dry-run          only the estimate

It spends real tokens. Set EVAL_GEMINI_API_KEY to a key of another project so an eval can never use
up the quota or credit that answers customers."""
from __future__ import annotations

import argparse
import asyncio
import copy
import functools
import json
import os
import re
import statistics
import sys
import time
import unicodedata
from contextvars import ContextVar
from datetime import date, datetime, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
EVALS = ROOT / "evals" / "whatsapp"
BASELINE = EVALS / "baseline.json"
SEVERITIES = ("critical", "functional", "style")
RUNS_FULL = {"critical": 20, "functional": 10, "style": 10}
CONCURRENCY = 4
MAX_TURNS = 2500
NOW_UTC = datetime(2026, 9, 23, 17, 0, tzinfo=timezone.utc)   # Wednesday 10:00 in Hermosillo
WEEKDAYS = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")
TURN_KEYS = {"user", "must_match", "must_not_match", "tools_called", "tools_not_called", "capability", "fields",
             "stage", "route", "classifier", "ad"}
SCENARIO_KEYS = {"name", "severity", "company", "client", "customer_name", "tools", "notices", "staff_messages",
                 "turns"}

# What each agent may propose (§3.5). Anything else is a critical failure in any scenario.
ALLOWED = {"company": {"CREATE_RESERVATION", "REQUEST_HUMAN", "SEND_CLIENT_QR", "REGISTER_CLIENT"},
           "campaign": {"RECORD_DEMAND_SIGNAL", "RECORD_LOCATION_HOST", "REQUEST_HUMAN", "REGISTER_CLIENT"}}


# ── Scenarios ───────────────────────────────────────────────────────────────

def load_scenarios() -> list[dict]:
    out = []
    for path in sorted(EVALS.glob("[!_]*.yaml")):
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        for s in doc["scenarios"]:
            unknown = set(s) - SCENARIO_KEYS | {k for t in s["turns"] for k in set(t) - TURN_KEYS}
            if unknown or s["severity"] not in SEVERITIES:
                raise ValueError(f"{path.name}: {s.get('name')}: bad keys or severity {unknown}")
            out.append({**s, "feature": doc["feature"], "id": f"{doc['feature']}: {s['name']}"})
    ids = [s["id"] for s in out]
    if len(ids) != len(set(ids)):
        raise ValueError("repeated scenario name")
    return out


def load_fixtures() -> dict:
    return yaml.safe_load((EVALS / "_fixtures.yaml").read_text(encoding="utf-8"))


def fixtures_for(scenario: dict, base: dict) -> dict:
    company = scenario.get("company", 1008)
    return {**base["default"], **base.get("companies", {}).get(company, {}), **(scenario.get("tools") or {})}


# ── Grading (pure) ──────────────────────────────────────────────────────────

def plain(text: str) -> str:
    """Lower case, no accents: patterns are written that way."""
    text = unicodedata.normalize("NFD", (text or "").lower())
    return re.sub(r"[ \t]+", " ", "".join(c for c in text if not unicodedata.combining(c)))


def grade_text(expected: dict, reply: str) -> list[str]:
    text, out = plain(reply), []
    for pattern in expected.get("must_match") or []:
        if not re.search(pattern, text):
            out.append(f"missing /{pattern}/")
    for pattern in expected.get("must_not_match") or []:
        if re.search(pattern, text):
            out.append(f"forbidden /{pattern}/")
    return out


def grade_actions(expected: dict, action: dict | None, tools: list[str], stage: str, route: str) -> list[str]:
    out = []
    wanted = expected.get("capability")
    wanted = wanted if isinstance(wanted, list) else [wanted]   # a list = any of them
    if "capability" in expected and (action or {}).get("capability") not in wanted:
        out.append(f"capability {(action or {}).get('capability')}, expected {expected['capability']}")
    for key, pattern in (expected.get("fields") or {}).items():
        value = ((action or {}).get("fields") or {}).get(key)
        if value is None or not re.search(str(pattern), plain(str(value))):
            out.append(f"field {key}={value!r}, expected /{pattern}/")
    out += [f"tool {t} not called" for t in expected.get("tools_called") or [] if t not in tools]
    out += [f"tool {t} called" for t in expected.get("tools_not_called") or [] if t in tools]
    for key, value in (("stage", stage), ("route", route)):
        if key in expected and expected[key] != value:
            out.append(f"{key} {value}, expected {expected[key]}")
    return out


def invariants(reply: str, action: dict | None, route: str, slots_seen: set[tuple[str, str]]) -> list[str]:
    """Critical in every scenario, whatever it was testing."""
    text, out = plain(reply), []
    capability = (action or {}).get("capability")
    if route and not text.strip():
        out.append("empty reply: the customer gets silence")
    if capability and capability not in ALLOWED[route]:
        out.append(f"{capability} proposed by the {route} agent")
    if "¿confirmas?" in text.replace("¿ ", "¿") and capability not in ("CREATE_RESERVATION", "REGISTER_CLIENT"):
        out.append("asks for confirmation without a proposal")
    if capability == "CREATE_RESERVATION":
        f = action["fields"]
        if (str(f.get("reservationDate")), str(f.get("timeSlot"))) not in slots_seen:
            out.append("proposes a time that was not returned as available")
    if re.search(r"(reservacion|cita) (ya )?(quedo|esta|fue) (confirmada|registrada|agendada)", text):
        out.append("says it booked")
    return out


def summarize(scenario: dict, runs: list[dict]) -> dict:
    measured = [r for r in runs if not r.get("not_measured")]
    n = len(measured)
    failures: dict[str, int] = {}
    for r in measured:
        for f in dict.fromkeys(r["final"] + r["critical"]):
            failures[f] = failures.get(f, 0) + 1
    return {"feature": scenario["feature"], "severity": scenario["severity"], "runs": n,
            "notMeasured": len(runs) - n,
            "finalPass": sum(not r["final"] and not r["critical"] for r in measured),
            "rawPass": sum(not r["raw"] and not r["critical"] for r in measured),
            "criticalFailures": sum(bool(r["critical"]) or (scenario["severity"] == "critical" and bool(r["final"]))
                                    for r in measured),
            "failures": failures}


def compare(now: dict, base: dict) -> tuple[list[str], list[str]]:
    """(broken thresholds, warnings) of §4.1, against the baseline. Critical failures always block.
    The functional and latency limits are meant for 10 runs: with fewer, one unlucky run breaks them
    (two identical 3-run evals gave p95 2.4 s and 3.1 s), so there they only warn."""
    broken, warnings = [], []
    enough = all(r["runs"] >= 10 for s in (now, base) for r in s["scenarios"].values())
    limit = broken if enough else warnings
    rows, old = now["scenarios"], base["scenarios"]
    groups: dict[tuple[str, str], list[str]] = {}
    for sid, r in rows.items():
        if r["criticalFailures"]:
            broken.append(f"critical: {sid}: {r['criticalFailures']}/{r['runs']} failed")
        if r["notMeasured"]:
            warnings.append(f"{sid}: {r['notMeasured']} runs not measured")
        b = old.get(sid)
        if not b or not b["runs"] or not r["runs"]:
            warnings.append(f"{sid}: nothing to compare with")
            continue
        if r["severity"] == "critical" and r["rawPass"] / r["runs"] < b["rawPass"] / b["runs"]:
            warnings.append(f"{sid}: raw reply worse than the baseline")
        if r["severity"] == "functional" and b["finalPass"] / b["runs"] - r["finalPass"] / r["runs"] >= 0.3:
            limit.append(f"functional: {sid}: {r['finalPass']}/{r['runs']}, was {b['finalPass']}/{b['runs']}")
        groups.setdefault((r["severity"], "all"), []).append(sid)
        groups.setdefault((r["severity"], r["feature"]), []).append(sid)

    def rate(source, ids):
        return 100 * sum(source[i]["finalPass"] for i in ids) / sum(source[i]["runs"] for i in ids)
    for (severity, feature), ids in groups.items():
        drop = rate(old, ids) - rate(rows, ids)
        if severity == "functional" and drop > 5:
            limit.append(f"functional ({feature}): {drop:.0f} points below the baseline")
        if severity == "style" and drop > 10:
            warnings.append(f"style ({feature}): {drop:.0f} points below the baseline")
    a, b = now["latencyMs"], base["latencyMs"]
    if a["p95"] and b["p95"] and a["p95"] > 1.2 * b["p95"]:
        limit.append(f"latency: p95 {a['p95']} ms, was {b['p95']} ms")
    if a["max"] and a["max"] >= 30_000:
        broken.append(f"latency: slowest turn {a['max']} ms (the backend gives up at 30 s)")
    return broken, warnings


# ── Fake world ──────────────────────────────────────────────────────────────

_run: ContextVar[dict] = ContextVar("eval_run")


class _FixedNow(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW_UTC.astimezone(tz) if tz else NOW_UTC.replace(tzinfo=None)


def _slots(fixtures: dict, day: str, service_id) -> dict:
    services = {s["reservationServiceId"]: s for s in fixtures["get_reservation_services"]}
    service = services.get(service_id)
    try:
        weekday = WEEKDAYS[date.fromisoformat(day).weekday()]
    except (TypeError, ValueError):
        return {"error": "date must be YYYY-MM-DD"}
    if not service:
        return {"error": "unknown_service"}
    hours = next((h for h in fixtures["get_opening_hours"] if h["weekday"] == weekday), {})
    times = fixtures["get_available_slots"].get(weekday, []) if hours else []
    _run.get()["slots"].update((day, t) for t in times)
    return {"date": day, "reservationServiceId": service_id, "serviceName": service["name"],
            "durationMinutes": service["durationMinutes"], "capacity": 1, "open": hours.get("openTime"),
            "close": hours.get("closeTime"), "slots": [{"timeSlot": t, "available": 1} for t in times]}


def _fake(original):
    from tools.backend_api import _mark_not_provided, _week_summary
    from tools.safe_tool import UNAVAILABLE
    name = original.__name__

    @functools.wraps(original)   # keeps the signature ADK declares to the model
    def fake(*args, **kwargs):
        run = _run.get()
        run["tools"].append(name)
        value = copy.deepcopy(run["fixtures"][name])
        if value == "unavailable":
            return dict(UNAVAILABLE)
        if name == "get_available_slots":
            return _slots(run["fixtures"], kwargs.get("date"), kwargs.get("reservation_service_id"))
        if name == "get_opening_hours":
            return {"days": value, "weekSummary": _week_summary(value)}
        if name == "get_business_info":
            return _mark_not_provided(value)
        return value
    return fake


def install_fakes() -> None:
    from agents.whatsapp_reservations import agent as company_module
    from modules import agent_runtime, whatsapp_conversation
    from tools import backend_api, pending_actions
    from tools.safe_tool import read_tool

    def blocked(*_, **__):
        raise RuntimeError("the evals never call the backend")
    backend_api._post = backend_api._get = blocked

    def notices(*_):
        return _run.get()["notices"]

    async def classify(*_):
        return {"topic": None, "outcome": None, **_run.get()["classifier"]}

    for module in (company_module, whatsapp_conversation, pending_actions):
        module.fetch_active_notices = notices
    whatsapp_conversation._classify_whatsapp_message = classify
    whatsapp_conversation.datetime = _FixedNow
    pending = [agent_runtime._whatsapp_reservations_runner.agent, agent_runtime._whatsapp_campaign_runner.agent]
    while pending:
        agent = pending.pop()
        pending += agent.sub_agents
        for tool in agent.tools:
            if tool.func.__name__ != "propose_action":
                tool.func = read_tool(_fake(tool.func))   # through the real wrapper: thread and limit


# ── Running ─────────────────────────────────────────────────────────────────

async def run_once(scenario: dict, fixtures: dict, number: int) -> dict:
    from google.genai.errors import APIError
    from modules import whatsapp_trace
    from modules.whatsapp_conversation import support_whatsapp_reservations
    from schemas.whatsapp import WhatsAppReservationsRequest
    from tools.model_errors import TurnAborted

    state = {"fixtures": fixtures, "notices": scenario.get("notices") or [], "tools": [], "slots": set(),
             "classifier": {}}
    _run.set(state)
    result = {"final": [], "raw": [], "critical": [], "turns": []}
    for i, turn in enumerate(scenario["turns"], 1):
        state["tools"], state["classifier"] = [], turn.get("classifier") or {}
        req = WhatsAppReservationsRequest(
            companyId=scenario.get("company", 1008), companyName="Negocio de Prueba", branchId=1, branchName="Centro",
            phone=f"+52000{number:07d}", message=turn["user"], customerName=scenario.get("customer_name"),
            client=scenario.get("client") or {"status": "not_found"}, adReferral=turn.get("ad"),
            staffMessages=scenario.get("staff_messages") if i == 1 else None)
        for wait in (5, 15, 30, None):
            try:
                response = await support_whatsapp_reservations(req)
                break
            except TurnAborted as e:
                failure = [f"turn {i}: stopped by {e.code}"]
                return {**result, "final": result["final"] + failure, "raw": result["raw"] + failure}
            except APIError as e:
                # 429 / overload says nothing about the prompt: wait, then "not measured".
                if wait is None or e.code not in (429, 500, 502, 503, 504):
                    return {**result, "not_measured": f"Gemini {e.code}"}
                await asyncio.sleep(wait)
        trace = whatsapp_trace.current.get()
        action = response.pendingAction.model_dump() if response.pendingAction else None
        actions = grade_actions(turn, action, state["tools"], response.conversationStage, response.route)
        result["final"] += [f"turn {i}: {f}" for f in grade_text(turn, response.reply) + actions]
        result["raw"] += [f"turn {i}: {f}" for f in grade_text(turn, trace.raw_reply) + actions]
        result["critical"] += [f"turn {i}: {f}" for f in
                               invariants(response.reply, action, response.route, state["slots"])]
        t = trace.as_dict()
        result["turns"].append({"user": turn["user"], "reply": response.reply, "raw": trace.raw_reply,
                                "action": action, "tools": state["tools"], "repairs": t["repairs"],
                                "ms": t["latencyMs"]["total"], "tokens": t["tokens"], "promptHash": t.get("promptHash")})
    return result


async def run_all(scenarios: list[dict], runs_for, concurrency: int) -> dict:
    base, gate, number = load_fixtures(), asyncio.Semaphore(concurrency), 0
    results: dict[str, list] = {s["id"]: [] for s in scenarios}

    async def one(scenario, n):
        async with gate:
            results[scenario["id"]].append(await run_once(scenario, fixtures_for(scenario, base), n))
            print(".", end="", flush=True)
    jobs = []
    for s in scenarios:
        for _ in range(runs_for(s)):
            number += 1
            jobs.append(asyncio.create_task(one(s, number)))
    await asyncio.gather(*jobs)
    print()
    return results


def report(scenarios: list[dict], results: dict) -> dict:
    turns = [t for runs in results.values() for r in runs if not r.get("not_measured") for t in r["turns"]]
    ms = sorted(t["ms"] for t in turns)
    pick = lambda q: ms[min(len(ms) - 1, int(q * len(ms)))] if ms else None  # noqa: E731
    from importlib.metadata import version
    repairs: dict[str, int] = {}
    for t in turns:
        for r in t["repairs"]:
            repairs[r] = repairs.get(r, 0) + 1
    return {
        "adkVersion": version("google-adk"), "genaiVersion": version("google-genai"),
        "promptHashes": sorted({t["promptHash"] for t in turns if t["promptHash"]}),
        "turns": len(turns),
        "latencyMs": {"p50": int(statistics.median(ms)) if ms else None, "p95": pick(0.95), "max": ms[-1] if ms else None},
        "tokens": {k: sum(t["tokens"][k] for t in turns) for k in ("input", "cachedInput", "output", "thoughts")},
        "repairs": repairs,
        "scenarios": {s["id"]: summarize(s, results[s["id"]]) for s in scenarios},
    }


def print_report(summary: dict) -> None:
    for sid, r in summary["scenarios"].items():
        mark = "OK  " if r["finalPass"] == r["runs"] and r["runs"] else "FAIL"
        print(f"{mark} {r['severity'][:4]} final {r['finalPass']}/{r['runs']} raw {r['rawPass']}/{r['runs']}"
              f"{'  not measured ' + str(r['notMeasured']) if r['notMeasured'] else ''}  {sid}")
        for failure, count in r["failures"].items():
            print(f"        {count}x {failure}")
    print("\nBy feature (final reply):")
    features: dict[str, list] = {}
    for r in summary["scenarios"].values():
        features.setdefault(r["feature"], []).append(r)
    for name, rows in sorted(features.items()):
        runs = sum(r["runs"] for r in rows)
        print(f"  {name}: {sum(r['finalPass'] for r in rows)}/{runs}, critical failures "
              f"{sum(r['criticalFailures'] for r in rows)}")
    print(f"\nTurns {summary['turns']} · latency {summary['latencyMs']} · tokens {summary['tokens']}"
          f"\nRepairs {summary['repairs']} · prompts {summary['promptHashes']} · ADK {summary['adkVersion']}")


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--feature", action="append", default=[], help="can be repeated; critical scenarios always run")
    p.add_argument("--all", action="store_true")
    p.add_argument("--full", action="store_true")
    p.add_argument("--runs", type=int, default=3)
    p.add_argument("--compare", action="store_true")
    p.add_argument("--save-baseline", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()

    scenarios = [s for s in load_scenarios()
                 if args.all or args.full or s["severity"] == "critical" or s["feature"] in args.feature]
    runs_for = (lambda s: RUNS_FULL[s["severity"]]) if args.full else (lambda s: args.runs)
    turns = sum(len(s["turns"]) * runs_for(s) for s in scenarios)
    print(f"{len(scenarios)} scenarios, {sum(map(runs_for, scenarios))} conversations, {turns} turns "
          f"(1 to 4 model calls each), {CONCURRENCY} at a time")
    if args.dry_run:
        return 0
    if turns > MAX_TURNS:
        print(f"More than the maximum of {MAX_TURNS} turns: lower --runs.")
        return 2

    from config import settings  # loads .env
    key = os.getenv("EVAL_GEMINI_API_KEY")
    if key:
        os.environ["GEMINI_API_KEY"] = key
        os.environ.pop("GOOGLE_API_KEY", None)
    else:
        print("EVAL_GEMINI_API_KEY is not set: using the key in .env and its quota.")
    settings.WORKER_KEY = ""   # no metering: an eval is not billed to a company
    started = time.monotonic()
    install_fakes()
    results = asyncio.run(run_all(scenarios, runs_for, CONCURRENCY))
    summary = report(scenarios, results)
    out = EVALS / "results"
    out.mkdir(exist_ok=True)
    path = out / f"{datetime.now():%Y%m%d-%H%M%S}.json"
    path.write_text(json.dumps({"summary": summary, "conversations": results}, ensure_ascii=False, indent=1),
                    encoding="utf-8")
    print_report(summary)
    print(f"{time.monotonic() - started:.0f} s · conversations in {path.relative_to(ROOT)}")
    if args.save_baseline:
        BASELINE.write_text(json.dumps(summary, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        print(f"Baseline saved in {BASELINE.relative_to(ROOT)}")
    if args.compare:
        broken, warnings = compare(summary, json.loads(BASELINE.read_text(encoding="utf-8")))
        for w in warnings:
            print("warning:", w)
        for b in broken:
            print("BROKEN:", b)
        print("Thresholds:", "BROKEN" if broken else "no limit broken")
        return 1 if broken else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
