"""Phase 0b protections (docs/whatsapp-agents-structure.md §3.5 and §3.8), with the real ADK, agents
and tools; only the model and the backend are fake."""
import asyncio
import json
import logging
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_response import LlmResponse
from google.genai import types

from agents import whatsapp_campaign_agent, whatsapp_reservations_agent
from modules import agent_runtime, sessions, whatsapp_conversation, whatsapp_trace
from modules.whatsapp_conversation import support_whatsapp_reservations
from schemas.whatsapp import WhatsAppReservationsRequest
from tools import backend_api, operational_notices, safe_tool
from tools.model_errors import TurnAborted

USAGE = types.GenerateContentResponseUsageMetadata(prompt_token_count=10, candidates_token_count=1)
BOOKING = {"reservationServiceId": 5, "reservationDate": "2099-11-18", "timeSlot": "10:00", "clientName": "Ana"}


def _call(name, **args):
    return types.Part(function_call=types.FunctionCall(name=name, args=args))


class FakeModel(BaseLlm):
    model: str = "fake"
    script: list = []      # one per call: Part, str, or an async function returning one of them
    seen: list = []

    async def generate_content_async(self, llm_request, stream=False):
        self.seen.append([p.text for c in llm_request.contents for p in c.parts or [] if p.text])
        step = self.script[min(len(self.seen), len(self.script)) - 1]
        if callable(step):
            step = await step()
        parts = step if isinstance(step, list) else [types.Part(text=step) if isinstance(step, str) else step]
        yield LlmResponse(content=types.Content(role="model", parts=parts), usage_metadata=USAGE)


@pytest.fixture
def chat(monkeypatch):
    async def classify(*_):
        return {"topic": None, "outcome": None}
    monkeypatch.setattr(whatsapp_conversation, "_classify_whatsapp_message", classify)
    monkeypatch.setattr(operational_notices, "_post", lambda *_: {"operationalNotices": []})
    monkeypatch.setattr(sessions._session_service, "sessions", {})
    operational_notices._cache.clear()

    def use(*script, agent=whatsapp_reservations_agent):
        fake = FakeModel(script=list(script), seen=[])
        monkeypatch.setattr(agent, "model", fake)
        return fake
    return use


def _req(message="hola", company=1008, phone="+526620000001", **more):
    return WhatsAppReservationsRequest(companyId=company, phone=phone, message=message, **more)


async def _history(phone="+526620000001", company=1008):
    key = f"wa-reservations-{company}-0-{phone}"
    s = await sessions._session_service.get_session(
        app_name="loan_agents_whatsapp_reservations", user_id=key, session_id=key)
    return [p.text.split("\n")[0] for e in s.events for p in (e.content.parts if e.content else []) if p.text], s


# ── Allowed actions ─────────────────────────────────────────────────────────

def _propose(agent, capability, fields, company=1008):
    tool = next(t for t in agent.tools if t.name == "propose_action")
    ctx = SimpleNamespace(state={"wa_company_id": company, "wa_branch_id": None})
    return asyncio.run(tool.func(capability, fields, "x", ctx)), ctx.state.get("pending_action")


@pytest.mark.parametrize("capability", ["CREATE_EXPENSE", "CREATE_CLIENT", "RECORD_DEMAND_SIGNAL", "INVENTADA"])
def test_the_company_agent_can_not_propose_what_is_not_its_own(chat, capability):
    out, pending = _propose(whatsapp_reservations_agent, capability, {"anything": 1})
    assert out["proposed"] is False and pending is None


def test_allowed_actions_still_go_through(chat):
    for agent, capability, fields in (
            (whatsapp_reservations_agent, "CREATE_RESERVATION", BOOKING),
            (whatsapp_reservations_agent, "REQUEST_HUMAN", {"reason": "x"}),
            (whatsapp_reservations_agent, "SEND_CLIENT_QR", {}),
            (whatsapp_reservations_agent.sub_agents[0], "REGISTER_CLIENT", {"fullName": "Ana López"}),
            (whatsapp_campaign_agent, "REQUEST_HUMAN", {"reason": "x"})):
        out, pending = _propose(agent, capability, fields)
        assert pending and pending["capability"] == capability, (capability, out)


def test_campaign_actions_only_for_a_company_running_it(chat):
    fields = {"service": "SELF_SERVICE"}
    out, pending = _propose(whatsapp_campaign_agent, "RECORD_DEMAND_SIGNAL", fields, company=1008)
    assert "disponible" in out["errors"][0] and pending is None
    out, _ = _propose(whatsapp_campaign_agent, "RECORD_DEMAND_SIGNAL", fields, company=1)
    assert out["proposed"] or "disponible" not in out["errors"][0]


def test_the_model_is_told_and_nothing_reaches_the_backend(chat):
    fake = chat(_call("propose_action", capability="CREATE_EXPENSE", fields={"a": 1}, confirmation_summary="x"),
                "Eso no lo puedo hacer por aquí.")
    resp = asyncio.run(support_whatsapp_reservations(_req("registra un gasto")))
    assert resp.pendingAction is None and resp.reply.startswith("Eso no")
    assert len(fake.seen) == 2


def _two(first, second, turns=("t1", "t1")):
    tool = next(t for t in whatsapp_reservations_agent.tools if t.name == "propose_action")
    state = {"wa_company_id": 1008, "wa_branch_id": None}
    out = [asyncio.run(tool.func(capability, fields, "x", SimpleNamespace(state=state, invocation_id=turn)))
           for (capability, fields), turn in zip((first, second), turns)]
    return out[1], state["pending_action"]


QR, HUMAN, BOOK = ("SEND_CLIENT_QR", {}), ("REQUEST_HUMAN", {"reason": "x"}), ("CREATE_RESERVATION", BOOKING)


def test_a_second_action_in_the_turn_is_refused_not_lost(chat):
    out, pending = _two(QR, BOOK)
    assert "NO se hizo" in out["errors"][0] and pending["capability"] == "SEND_CLIENT_QR"
    out, pending = _two(HUMAN, QR)
    assert out["proposed"] is False and pending["capability"] == "REQUEST_HUMAN"


def test_a_correction_a_handoff_or_a_new_turn_go_through(chat):
    out, pending = _two(BOOK, ("CREATE_RESERVATION", {**BOOKING, "timeSlot": "11:00"}))
    assert out["proposed"] and pending["fields"]["timeSlot"] == "11:00"
    out, pending = _two(BOOK, HUMAN)
    assert out["proposed"] and pending["capability"] == "REQUEST_HUMAN"
    out, pending = _two(QR, BOOK, turns=("t1", "t2"))
    assert out["proposed"] and pending["capability"] == "CREATE_RESERVATION"


def test_two_actions_in_one_step_through_the_real_adk(chat):
    async def both():
        return [_call("propose_action", capability="SEND_CLIENT_QR", fields={}, confirmation_summary="x"),
                _call("propose_action", capability="CREATE_RESERVATION", fields=BOOKING, confirmation_summary="x")]
    chat(both, "Va tu QR. La cita la vemos en tu siguiente mensaje.")
    resp = asyncio.run(support_whatsapp_reservations(_req("mi QR y resérvame")))
    assert resp.pendingAction.capability == "SEND_CLIENT_QR" and resp.pendingAction.fields == {}


# ── Tools off the event loop ────────────────────────────────────────────────

def _slow_backend(monkeypatch, seconds):
    def slow(*_):
        time.sleep(seconds)
        return {}
    monkeypatch.setattr(backend_api, "_post", slow)
    monkeypatch.setattr(backend_api, "_get", slow)


def test_a_slow_tool_does_not_freeze_other_chats(chat, monkeypatch):
    _slow_backend(monkeypatch, 0.6)
    chat(_call("get_promotions", company_id=1), "No pude revisarlo.")

    async def main():
        worst, done = 0.0, asyncio.create_task(support_whatsapp_reservations(_req("¿promos?")))
        while not done.done():
            t = time.monotonic()
            await asyncio.sleep(0.01)
            worst = max(worst, time.monotonic() - t)
        await done
        return worst
    assert asyncio.run(main()) < 0.3


def test_a_tool_over_its_limit_is_unavailable(chat, monkeypatch):
    monkeypatch.setattr(safe_tool, "READ_SECONDS", 0.1)
    _slow_backend(monkeypatch, 0.5)
    chat(_call("get_promotions", company_id=1), "No pude revisar las promociones.")
    t = time.monotonic()
    resp = asyncio.run(support_whatsapp_reservations(_req("¿promos?")))
    assert resp.conversationStage == "error" and "de nuevo" in resp.reply
    assert time.monotonic() - t < 1.5


def test_the_request_to_the_backend_gets_the_short_limit(monkeypatch):
    seen = []

    def post(*_, timeout, **__):
        seen.append(timeout)
        raise RuntimeError
    monkeypatch.setattr(backend_api.httpx, "post", post)

    async def in_chat():
        with pytest.raises(RuntimeError):
            await safe_tool.run_bounded(backend_api._post, "/x", {})
    asyncio.run(in_chat())
    with pytest.raises(RuntimeError):
        backend_api._post("/x", {})      # every other agent keeps the 15 s
    assert 4.5 < seen[0] <= 5.0 and seen[1] == 15.0


def test_a_read_that_was_given_up_makes_no_more_requests(monkeypatch):
    monkeypatch.setattr(safe_tool, "READ_SECONDS", 0.1)
    requests = []

    def post(*_, **__):
        requests.append(1)
        time.sleep(0.2)
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {})
    monkeypatch.setattr(backend_api.httpx, "post", post)

    def two_requests():
        """x"""
        backend_api._post("/a", {})
        backend_api._post("/b", {})

    async def main():
        assert (await safe_tool.read_tool(two_requests)())["status"] == "unavailable"
        await asyncio.sleep(0.4)
    asyncio.run(main())
    assert len(requests) == 1


def test_a_hung_backend_does_not_pile_up_threads_or_work(monkeypatch):
    monkeypatch.setattr(safe_tool, "READ_SECONDS", 0.2)
    started = []

    def hung():
        """x"""
        started.append(1)
        time.sleep(0.6)

    async def main():
        t = time.monotonic()
        out = await asyncio.gather(*(safe_tool.read_tool(hung)() for _ in range(200)))
        assert time.monotonic() - t < 0.6 and all(o["status"] == "unavailable" for o in out)
        await asyncio.sleep(1)
        assert len(started) <= 32                    # the other 168 were dropped, not queued for later
        assert await safe_tool.read_tool(lambda: "ok")() == "ok"   # and the pool works again
    asyncio.run(main())
    assert sum(t.name.startswith("read-tool") for t in threading.enumerate()) <= 32


def test_a_tool_that_ends_after_the_turn_changes_nothing(chat, monkeypatch):
    monkeypatch.setattr(whatsapp_conversation, "_TURN_SECONDS", 0.2)
    finished = []

    def slow(*_):
        time.sleep(0.5)
        finished.append(1)
        return {"result": [{"businessFaqs": [{"question": "q", "answer": "respuesta tardía"}]}]}
    monkeypatch.setattr(backend_api, "_post", slow)
    chat(_call("get_faqs", company_id=1), "nunca")

    async def main():
        with pytest.raises(TurnAborted):
            await support_whatsapp_reservations(_req())
        before = await _history()
        await asyncio.sleep(0.6)
        after = await _history()
        assert finished and before[0] == after[0] == [] and before[1].state == after[1].state
    asyncio.run(main())


READS = {"get_reservation_services", "get_opening_hours", "get_available_slots", "get_promotions", "get_business_info",
         "get_faqs", "get_my_reward_points", "get_machine_availability", "get_my_registration"}


def test_only_known_reads_run_in_threads():
    """A late thread can't be stopped, so nothing with side effects may be one. A new name here is a decision."""
    def tools(agent):
        return {t.name for t in agent.tools} | {n for a in agent.sub_agents for n in tools(a)}
    names = tools(whatsapp_reservations_agent) | tools(whatsapp_campaign_agent)
    assert names - {"propose_action"} == READS


def test_slow_notices_do_not_block_a_booking(chat, monkeypatch):
    monkeypatch.setattr(safe_tool, "READ_SECONDS", 0.1)
    monkeypatch.setattr(operational_notices, "_post", lambda *_: time.sleep(0.4))
    out, pending = _propose(whatsapp_reservations_agent, "CREATE_RESERVATION", BOOKING)
    assert out == {"proposed": True} and pending


# ── Limits of the turn ──────────────────────────────────────────────────────

async def _forever():
    await asyncio.sleep(60)


def test_an_abandoned_turn_leaves_the_chat_as_it_was(chat, monkeypatch):
    monkeypatch.setattr(whatsapp_conversation, "_TURN_SECONDS", 0.4)
    fake = chat("Hola, ¿en qué te ayudo?", _call("get_faqs", company_id=1), _forever, "Aquí sigo.")
    monkeypatch.setattr(backend_api, "_post", lambda *_: {})
    monkeypatch.setattr(backend_api, "_get", lambda *_: {})

    async def main():
        await support_whatsapp_reservations(_req("hola"))
        before, s1 = await _history()
        with pytest.raises(TurnAborted) as e:
            await support_whatsapp_reservations(_req("mensaje perdido"))
        assert e.value.code == "turn_timeout"
        await asyncio.sleep(0.2)          # nothing left running adds to it later
        after, s2 = await _history()
        assert after == before and s2.state == s1.state and s2.last_update_time == s1.last_update_time
        assert (await support_whatsapp_reservations(_req("¿sigues ahí?"))).reply == "Aquí sigo."
    asyncio.run(main())
    assert not any("mensaje perdido" in t for t in fake.seen[-1])
    assert sessions._turns == {}


def test_a_reply_finished_but_not_sent_is_forgotten_too(chat, monkeypatch):
    monkeypatch.setattr(whatsapp_conversation, "_TURN_SECONDS", 0.3)
    monkeypatch.setattr(whatsapp_conversation, "_classify_whatsapp_message", lambda *_: _forever())
    chat("Tu respuesta")

    async def main():
        with pytest.raises(TurnAborted):
            await support_whatsapp_reservations(_req())
        assert (await _history())[0] == []
    asyncio.run(main())


def test_an_agent_that_never_answers_stops_at_8_model_calls(chat, monkeypatch):
    monkeypatch.setattr(backend_api, "_post", lambda *_: {})
    monkeypatch.setattr(backend_api, "_get", lambda *_: {})
    fake = chat(_call("get_faqs", company_id=1))

    async def main():
        with pytest.raises(TurnAborted) as e:
            await support_whatsapp_reservations(_req())
        assert e.value.code == "model_call_limit"
        assert (await _history())[0] == []
    asyncio.run(main())
    assert len(fake.seen) == 8


def test_the_route_answers_503_with_the_code(chat, monkeypatch):
    from main import app
    monkeypatch.setattr(whatsapp_conversation, "_TURN_SECONDS", 0.2)
    chat(_forever)
    r = TestClient(app).post("/support/whatsapp-reservations", json=_req().model_dump())
    assert r.status_code == 503 and r.json() == {"detail": {"code": "turn_timeout"}}


# ── One turn at a time per customer ─────────────────────────────────────────

def test_two_messages_from_one_customer_go_in_order_and_others_do_not_wait(chat):
    running, most = [0], [0]

    async def slow():
        running[0] += 1
        most[0] = max(most[0], running[0])
        await asyncio.sleep(0.15)
        running[0] -= 1
        return "ok"
    chat(slow)

    async def main(*requests):
        most[0] = 0
        await asyncio.gather(*(support_whatsapp_reservations(r) for r in requests))
        return most[0]
    assert asyncio.run(main(_req("uno"), _req("dos"))) == 1
    assert [t for t in asyncio.run(_history())[0] if t in ("uno", "dos")] == ["uno", "dos"]
    assert asyncio.run(main(_req("uno", phone="+1"), _req("dos", phone="+2"))) == 2


# ── Trace ───────────────────────────────────────────────────────────────────

def test_trace_has_each_model_call_and_the_hidden_retries(chat, monkeypatch, caplog):
    monkeypatch.setattr(backend_api, "_post", lambda *_: {})
    monkeypatch.setattr(backend_api, "_get", lambda *_: {})

    async def slow_and_retried():
        logging.getLogger("google_genai._api_client").info("Retrying x in 1 seconds as it raised ServerError")
        await asyncio.sleep(0.2)
        return "Listo."
    chat(_call("get_faqs", company_id=1), slow_and_retried)
    caplog.set_level(logging.INFO, logger="whatsapp_trace")
    asyncio.run(support_whatsapp_reservations(_req()))
    trace = json.loads(next(r.getMessage() for r in caplog.records if r.name == "whatsapp_trace").split(" ", 1)[1])
    first, second = trace["modelCallsMs"]
    assert first < 150 <= second and trace["modelRetries"] == 1
    assert trace["latencyMs"]["queue"] < 100
    assert not any("Retrying" in r.getMessage() for r in caplog.records)


def test_trace_adds_up_the_cached_input_of_every_call(chat, monkeypatch, caplog):
    monkeypatch.setattr(backend_api, "_post", lambda *_: {})
    monkeypatch.setattr(backend_api, "_get", lambda *_: {})
    cached = types.GenerateContentResponseUsageMetadata(
        prompt_token_count=10, candidates_token_count=1, cached_content_token_count=7)
    caplog.set_level(logging.INFO, logger="whatsapp_trace")
    for usage, expected in ((cached, 14), (USAGE, 0)):     # Gemini leaves the field out without a hit
        monkeypatch.setitem(globals(), "USAGE", usage)
        chat(_call("get_faqs", company_id=1), "Listo.")
        caplog.clear()
        asyncio.run(support_whatsapp_reservations(_req()))
        line = next(r.getMessage() for r in caplog.records if r.name == "whatsapp_trace")
        tokens = json.loads(line.split(" ", 1)[1])["tokens"]
        assert tokens["input"] == 20 and tokens["cachedInput"] == expected
