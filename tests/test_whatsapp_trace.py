"""The trace line of each WhatsApp turn: useful, and without personal data."""
import asyncio
import json
import logging

import pytest
from google.adk.events import Event
from google.genai.errors import ServerError
from google.genai.types import Content, FunctionCall, FunctionResponse, Part

from modules import agent_runtime, whatsapp_conversation, whatsapp_trace
from schemas.whatsapp import WhatsAppReservationsRequest

PHONE = "+526629990001"


def _part_event(role, **part):
    return Event(author="x", content=Content(role=role, parts=[Part(**part)]))


def _turn(monkeypatch, caplog, events, phone=PHONE, message="Soy Ana Secreta", **more):
    async def run_async(**_):
        for e in events:
            if isinstance(e, Exception):
                raise e
            yield e

    async def classify(*_):
        return {"topic": None, "outcome": None}

    monkeypatch.setattr(agent_runtime._whatsapp_reservations_runner, "run_async", run_async)
    monkeypatch.setattr(whatsapp_conversation, "_classify_whatsapp_message", classify)
    monkeypatch.setattr(whatsapp_conversation, "fetch_active_notices", lambda *_: [])
    caplog.set_level(logging.INFO, logger="whatsapp_trace")
    caplog.clear()
    req = WhatsAppReservationsRequest(companyId=1008, phone=phone, message=message,
                                      customerName="Ana Secreta", **more)
    try:
        resp, error = asyncio.run(whatsapp_conversation.support_whatsapp_reservations(req)), None
    except Exception as e:  # noqa: BLE001
        resp, error = None, e
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("[whatsapp_trace] {")]
    assert len(lines) == 1
    return resp, error, json.loads(lines[0].split(" ", 1)[1]), lines[0]


def test_trace_has_tools_capabilities_and_repairs_but_no_personal_data(monkeypatch, caplog):
    monkeypatch.setattr(whatsapp_trace.settings, "WORKER_KEY", "k")
    fields = {"reason": "Ana Secreta 6629990001"}
    resp, _, trace, line = _turn(monkeypatch, caplog, [
        _part_event("model", function_call=FunctionCall(id="1", name="get_promotions", args={})),
        _part_event("user", function_response=FunctionResponse(id="1", name="get_promotions", response={"result": []})),
        _part_event("model", function_call=FunctionCall(id="2", name="propose_action",
                                                        args={"capability": "Ana Secreta", "fields": fields})),
        _part_event("user", function_response=FunctionResponse(id="2", name="propose_action",
                                                               response={"proposed": False, "errors": ["Ana Secreta"]})),
        _part_event("model", text="Listo, Ana Secreta. ¿Hay algo más en lo que te pueda ayudar?"),
    ])
    assert [t["name"] for t in trace["toolsCalled"]] == ["get_promotions", "propose_action"]
    assert trace["capabilitiesRefused"] == ["unknown"] and trace["capabilitiesProposed"] == []
    assert "any_more_question" in trace["repairs"]
    assert trace["turnId"] == resp.turnId and trace["route"] == "company" and trace["promptHash"]
    assert "Secreta" not in line and "6629990001" not in line


def test_the_line_is_written_with_the_apps_logging_level():
    import subprocess
    import sys
    code = ("import main\nfrom modules.whatsapp_trace import TurnTrace\nTurnTrace(1, 1, 'k').log()")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert "[whatsapp_trace] {" in out.stderr


def test_raw_reply_is_kept_for_the_evals(monkeypatch, caplog):
    text = "Abrimos a las 10. ¿Hay algo más en lo que te pueda ayudar?"

    async def run():
        resp = await whatsapp_conversation.support_whatsapp_reservations(
            WhatsAppReservationsRequest(companyId=1008, phone="+526629990002", message="¿a qué hora abren?"))
        return resp, whatsapp_trace.current.get()

    _turn(monkeypatch, caplog, [_part_event("model", text=text)])
    resp, trace = asyncio.run(run())
    assert trace.raw_reply == text and resp.reply == "Abrimos a las 10."


def test_failed_turn_is_traced_with_its_code(monkeypatch, caplog):
    _, error, trace, _ = _turn(monkeypatch, caplog, [
        ServerError(503, {"error": {"code": 503, "message": "busy", "status": "X"}})], phone="+526629990003")
    assert isinstance(error, ServerError) and trace["errorCode"] == "model_unavailable"


def test_a_broken_trace_never_breaks_the_reply(monkeypatch, caplog):
    def boom(*_):
        raise RuntimeError("x")
    monkeypatch.setattr(whatsapp_trace, "prompt_hash", boom)
    monkeypatch.setattr(whatsapp_trace.UsageMeter, "add", boom)
    resp, error, _, _ = _turn(monkeypatch, caplog, [_part_event("model", text="Hola")], phone="+526629990004")
    assert error is None and resp.reply == "Hola"


def test_conversation_ref_needs_the_key_and_hides_the_phone(monkeypatch):
    monkeypatch.setattr(whatsapp_trace.settings, "WORKER_KEY", "")
    assert whatsapp_trace.conversation_ref("wa-1") is None
    monkeypatch.setattr(whatsapp_trace.settings, "WORKER_KEY", "a")
    a = whatsapp_trace.conversation_ref("wa-1")
    assert a == whatsapp_trace.conversation_ref("wa-1") != whatsapp_trace.conversation_ref("wa-2")
    monkeypatch.setattr(whatsapp_trace.settings, "WORKER_KEY", "b")
    assert a != whatsapp_trace.conversation_ref("wa-1")


@pytest.mark.parametrize("company", [1, 1008])
def test_prompt_hash_follows_the_instruction(company):
    agent = agent_runtime._whatsapp_reservations_runner.agent
    assert len(whatsapp_trace.prompt_hash(agent, company)) == 12
    assert whatsapp_trace.prompt_hash(agent, 1) != whatsapp_trace.prompt_hash(agent, 1008)
