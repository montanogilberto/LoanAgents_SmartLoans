"""Personal references (call and WhatsApp): evidence of each answer, who may call, what is sent. No network, no model."""
import asyncio
from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_response import LlmResponse
from google.adk.runners import Runner
from google.genai import types
from starlette.websockets import WebSocketDisconnect

from agents.aval_voice import live_state
from agents.reference_voice import agent, rules
from agents.reference_whatsapp import agent as wa_agent
from config import settings
from modules import whatsapp_reference
from schemas.whatsapp import WhatsAppReferenceRequest
from voice import reference_bridge as bridge
from voice.call_token import sign_call_token

TEN_AM = datetime(2026, 11, 23, 10)     # Monday
GOOD = {"purpose": "reference", "companyId": 1008, "clientId": 40, "referenceId": 5, "companyName": "P",
        "referenceName": "Ana Hernández López", "applicantName": "Luis Ramírez", "noticeVersion": "v"}


K, D, O = "KNOWS", "DOES_NOT_KNOW", "OPTED_OUT"
ASK_REL, ASK, REFUSED, BUSY = (None, "relationship"), (None, "knows"), ("REFUSED", None), (None, "busy")
# One matrix for the rules, the call and the WhatsApp chat: (text, the model's answer, its relationship, result).
MATRIX = [
    ("Sí, es mi hermano", K, "FAMILY", (K, "FAMILY")), ("Es amigo mío", K, "FRIEND", (K, "FRIEND")),
    ("sí, es mi amigo", K, "FAMILY", (K, "FRIEND")),                             # their words win over the model
    ("Sí, trabajamos juntos", K, "WORK", (K, "WORK")), ("Sí, es mi vecino", K, "NEIGHBOR", (K, "NEIGHBOR")),
    ("Sí, es mi doctor", K, "OTHER", (K, "OTHER")), ("Lo conozco de otra manera", K, "OTHER", (K, "OTHER")),
    ("otra", K, "OTHER", (K, "OTHER")), ("es mi compañero de escuela", K, "WORK", (K, "OTHER")),
    ("sí, es mi cuñado", K, "OTHER", (K, "FAMILY")),                             # ñ: was recorded as OTHER
    ("somos amigos y trabajamos juntos", K, "WORK", (K, "WORK")),                # the model picks one they said
    # corrections that start with "no"
    ("No, soy su vecino", K, "NEIGHBOR", (K, "NEIGHBOR")), ("No es mi vecino, es mi amigo", K, "NEIGHBOR", (K, "FRIEND")),
    ("no soy su hermano soy su amigo", K, "FAMILY", (K, "FRIEND")),
    ("No es mi amigo, es mi compañero de trabajo", K, "FRIEND", (K, "WORK")),
    ("Sí lo conozco, pero no es mi familiar. Es mi vecino.", K, "FAMILY", (K, "NEIGHBOR")),
    # known, but how was not said: asked, never OTHER
    ("Sí, lo conozco", K, "OTHER", ASK_REL), ("Sí lo conozco, pero no recuerdo de dónde", K, "OTHER", ASK_REL),
    ("sí, es un conocido", K, "FRIEND", ASK_REL), ("sí, tengo su contacto", K, "OTHER", ASK_REL),
    ("sí, es buena persona", K, "OTHER", ASK_REL), ("sí, es muy trabajador", K, "WORK", ASK_REL),
    ("hola, quién eres? sí lo conozco", K, "OTHER", ASK_REL),
    # doubt, contradiction, a question, a refusal: nothing is recorded
    ("No lo conozco, aunque trabajamos juntos", D, "", ASK), ("No lo conozco, aunque trabajamos juntos", K, "WORK", ASK),
    ("no es mi vecino", K, "NEIGHBOR", ASK), ("¿Quién es?", D, "", ASK), ("¿es mi vecina Marta?", K, "NEIGHBOR", ASK),
    ("es mi problema", K, "OTHER", ASK), ("Prefiero no responder", D, "", REFUSED), ("Prefiero no responder", K, "OTHER", REFUSED),
    ("No estoy interesado en participar", D, "", REFUSED), ("No, gracias", D, "", ASK), ("No sé", D, "", ASK),
    ("sí claro", D, "", ASK), ("¿Quién eres?", K, "OTHER", ASK), ("¿Cuánto debe?", D, "", ASK),
    # willing but incomplete is asked; unwilling is respected, even if they know them
    ("Sí, lo conozco, pero no quiero decir cómo", K, "OTHER", REFUSED), ("prefiero no decir si es mi amigo", K, "FRIEND", REFUSED),
    ("no lo conozco, no me interesa", D, "", (D, None)),
    # a refusal is final, so only a clear one counts: "not now" or "not by phone" records nothing
    ("ahorita no puedo hablar", "REFUSED", "", BUSY), ("prefiero no responder ahorita", "REFUSED", "", BUSY),
    ("prefiero no hablar por teléfono", "REFUSED", "", BUSY), ("estoy manejando", K, "OTHER", BUSY),
    ("estoy ocupada, pero sí, es mi prima", K, "FAMILY", (K, "FAMILY")), ("sí, es mi amigo", "REFUSED", "", ASK),
    # they don't know them
    ("No lo conozco", D, "", (D, None)), ("Es número equivocado", D, "", (D, None)), ("no sé quién es", D, "", (D, None)),
    ("no, la verdad no", D, "", (D, None)),
    ("Es mi hermano", K, "FAMILY", (K, "FAMILY")), ("no", D, "", (D, None)),
    # a stop wins over anything else, whatever the model says; "not now" is not a stop
    ("es mi amigo pero ya no me escriban", K, "FRIEND", (O, None)), ("No me vuelva a llamar", D, "", (O, None)),
    ("no me llamen ahorita, estoy ocupada", O, "", BUSY),
    ("Prefiero no responder", O, "", REFUSED), ("sí, es mi amigo", O, "", (None, "stop_not_said")),
]


@pytest.mark.parametrize("text,answer,choice,out", MATRIX)
def test_rules(text, answer, choice, out):
    assert rules.check(answer, choice, text) == out


def _recorded(c):
    f = (c.state.get("pending_action") or {}).get("fields") or {}
    return f.get("answer"), f.get("relationship")


def _expected(out):
    return out if out[0] else (None, None)


@pytest.mark.parametrize("text,answer,choice,out", MATRIX)
def test_the_call_records_the_same(live, text, answer, choice, out):
    c = ctx(voice_identity_confirmed=True)
    hear(text)
    got = rec(c, answer, choice)
    assert (_recorded(c), got["recorded"]) == (_expected(out), out[0] is not None)
    if out == ASK_REL:
        assert got["say"] == rules.ASK_RELATIONSHIP


@pytest.mark.parametrize("text,answer,choice,out", MATRIX)
def test_whatsapp_records_the_same(text, answer, choice, out):
    c = SimpleNamespace(state={"reference_message": text})
    got = wa_agent.record_reference_answer(answer, choice, c)
    assert (_recorded(c), got["recorded"]) == (_expected(out), out[0] is not None)


STOPS = ["No me vuelva a llamar", "No quiero recibir más llamadas", "Sáquenme de su lista", "No me contacten nuevamente",
         "Ya no quiero que me contacten", "No deseo recibir llamadas", "Eliminen mi número", "No me busquen nuevamente",
         "Bórrenme de su base de datos", "quítenme de la lista", "ya no me escriban", "no me esté llamando", "BAJA",
         "ahorita no puedo, y ya no me llamen",
         "agrégueme a su lista de exclusión"]


@pytest.mark.parametrize("text,stop", [(t, True) for t in STOPS] + [(t, False) for t in (
    "No me llamo Ana", "no, me llamo Ana", "Luis no me llamó ayer", "no me ha llamado", "sí, llámeme mañana",
    "no me llamen tan tarde", "eliminé su número, pero es mi primo", "perdí su número", "Prefiero no responder",
    "No estoy interesado en participar")])
def test_stop(text, stop):
    assert rules.asks_to_stop(text) is stop


@pytest.mark.parametrize("text", STOPS)
def test_a_stop_on_the_call_reaches_the_backend_even_if_the_model_missed_it(text):
    r = bridge.CallResult("CA", 1008, 5, identityConfirmed=False, transcript=[{"speaker": "customer", "text": text}])
    bridge.ensure_outcome(r)
    assert r.answer == {"answer": O}


# ── the call ──
def ctx(**state):
    return SimpleNamespace(state={"reference_name": "Ana Hernández López", "reference_applicant_name": "Luis Ramírez",
                                  "reference_company_name": "P", **state})


@pytest.fixture
def live(monkeypatch):
    live_state.register("t")
    monkeypatch.setattr(live_state, "session_id_of", lambda c: "t")
    from agents.aval_voice import agent as aval
    monkeypatch.setattr(aval, "_TRANSCRIPT_WAIT_S", 0.0)
    yield
    live_state.unregister("t")


def hear(text):
    live_state.add_customer_text("t", f" {text} ")


def rec(c, answer, relationship=""):
    return asyncio.run(agent.record_answer(answer, relationship, "", c))


def test_call_identity_then_relationship_then_answer(live):
    c = ctx()
    hear("sí soy yo")
    assert rec(c, "KNOWS", "FRIEND")["recorded"] is False
    assert "Luis" not in str(asyncio.run(agent.confirm_reference_identity("sí soy yo", c)))
    hear("Ana Hernández")
    assert "Luis Ramírez" in asyncio.run(agent.confirm_reference_identity("Ana Hernández", c))["say"]
    hear("sí, lo conozco")
    assert rec(c, "KNOWS", "FRIEND") == {"recorded": False, "say": rules.ASK_RELATIONSHIP}
    hear("es mi primo")
    assert rec(c, "KNOWS", "FAMILY")["say"] == rules.SAY_RESULT["KNOWS"]
    assert c.state["pending_action"]["fields"] == {"answer": "KNOWS", "relationship": "FAMILY"}


def test_the_model_alone_records_nothing(live):
    c = ctx(voice_identity_confirmed=True)
    for _ in range(3):
        assert rec(c, "KNOWS", "FAMILY")["recorded"] is False
    assert "pending_action" not in c.state


def test_after_a_contradiction_the_next_answer_stands_on_its_own(live):
    c = ctx(voice_identity_confirmed=True)
    hear("no lo conozco, aunque trabajamos juntos")
    assert rec(c, K, "WORK")["recorded"] is False
    live_state.mark_agent_turn_end("t")
    hear("ah sí, es mi primo")
    assert rec(c, K, "FAMILY")["recorded"] is True and _recorded(c) == (K, "FAMILY")


@pytest.mark.parametrize("answer", [K, D, O, "REFUSED"])       # simulated calls: the model reported it as OPTED_OUT
def test_a_refusal_on_the_call_is_recorded_and_closes_it(live, answer):
    c = ctx(voice_identity_confirmed=True)
    hear("Prefiero no responder a eso.")
    assert rec(c, answer) == {"recorded": True, "say": rules.SAY_RESULT["REFUSED"]}
    assert _recorded(c) == REFUSED and agent.end_call(c) == {"ending": True}


def test_busy_records_nothing_and_lets_them_go(live):
    c = ctx(voice_identity_confirmed=True)
    hear("ahorita no puedo hablar, estoy manejando")
    got = rec(c, "REFUSED")
    assert got["recorded"] is False and "No insistas" in got["error"] and "pending_action" not in c.state
    assert agent.end_call(c) == {"ending": True}


def test_a_refusal_the_model_missed_reaches_the_backend_only_from_the_right_person():
    said = [{"speaker": "customer", "text": "prefiero no contestar"}]
    for confirmed, expected in ((True, {"answer": "REFUSED"}), (False, None)):
        r = bridge.CallResult("CA", 1008, 5, identityConfirmed=confirmed, transcript=list(said))
        bridge.ensure_outcome(r)
        assert r.answer == expected


def test_the_goodbye_is_never_cut(monkeypatch):
    """The hang-up waits for Twilio's mark; its fallback waits for the audio still queued, not a fixed time."""
    from tests.test_voice_secretary import FakeWS
    slept = []

    async def sleep(s):
        slept.append(s)
    call = bridge.TwilioCall(FakeWS([]), GOOD, stream_sid="MZ1", call_sid="CA9", runner=object())
    monkeypatch.setattr(bridge.asyncio, "sleep", sleep)
    call._playback_until = bridge.time.monotonic() + 25      # 25 s of goodbye still playing
    asyncio.run(call._hang_up_after_goodbye())
    assert slept[-1] > 26 and call._pending_mark


def test_a_stop_is_recorded_even_before_the_identity(live):
    c = ctx()
    hear("ya no me llamen")
    assert rec(c, "OPTED_OUT")["recorded"] is True


def test_call_refusals():
    assert bridge.refusal(GOOD, TEN_AM) is None
    for bad in ({"purpose": "aval"}, {"referenceId": None}, {"referenceId": True}, {"referenceName": "Ana"},
                {"applicantName": None}, {"companyName": ""}):
        assert bridge.refusal({**GOOD, **bad}, TEN_AM), bad
    assert bridge.refusal(GOOD, datetime(2026, 11, 22, 10)) == "sunday"


def test_context_hides_everything_but_the_first_name():
    text = str(bridge.build_call_context(GOOD, TEN_AM)).lower()
    assert "asistente virtual" in text and "grabada" not in text
    assert not any(w in text for w in ("hernández", "luis", "ramírez", "préstamo", "referencia"))


def test_the_result_carries_ids_and_the_answer_only(monkeypatch):
    sent = []
    monkeypatch.setattr(settings, "WORKER_KEY", "k")
    monkeypatch.setattr(settings, "SMARTLOANS_BACKEND_URL", "https://backend.test")
    monkeypatch.setattr(bridge.threading, "Thread", lambda target, daemon: SimpleNamespace(start=target))
    import httpx
    monkeypatch.setattr(httpx, "post", lambda url, json, headers, timeout: sent.append((url, json, headers))
                        or SimpleNamespace(status_code=200))
    r = bridge.CallResult("CA1", 1008, 5, transcript=[{"speaker": "customer", "text": "Ana, es mi primo"}],
                          proposals=[{"capability": "REFERENCE_ANSWER",
                                      "fields": {"answer": "KNOWS", "relationship": "FAMILY"}}])
    bridge.ensure_outcome(r)
    bridge.report_to_backend(r)
    assert sent == [("https://backend.test/credit-assessment/reference-call-result", {"referenceCall": [
        {"companyId": 1008, "referenceId": 5, "callSid": "CA1", "answer": "KNOWS", "relationship": "FAMILY"}]},
        {"X-Worker-Key": "k"})]
    assert "primo" not in str(r.safe_summary())
    bridge.report_to_backend(bridge.CallResult("CA2", 1008, 5))
    assert sent[-1][1]["referenceCall"][0]["answer"] == "NO_ANSWER"
    stop = bridge.CallResult("CA3", 1008, 5, transcript=[{"speaker": "customer", "text": "ya no me llamen"}])
    bridge.ensure_outcome(stop)
    assert stop.answer == {"answer": "OPTED_OUT"}


def test_a_failed_report_is_sent_again(monkeypatch):
    import httpx
    answers, waits = iter([RuntimeError("network"), 503, 200]), []

    def post(*a, **k):
        out = next(answers)
        if isinstance(out, Exception):
            raise out
        return SimpleNamespace(status_code=out)
    monkeypatch.setattr(settings, "WORKER_KEY", "k")
    monkeypatch.setattr(bridge.threading, "Thread", lambda target, daemon: SimpleNamespace(start=target))
    monkeypatch.setattr(bridge.time, "sleep", waits.append)
    monkeypatch.setattr(httpx, "post", post)
    bridge.report_to_backend(bridge.CallResult("CA1", 1008, 5))
    assert waits == [2, 15] and next(answers, None) is None


def test_an_aval_token_never_opens_the_reference_stream(monkeypatch):
    import main
    monkeypatch.delenv("TWILIO_AUTH_TOKEN", raising=False)
    monkeypatch.setenv("AVAL_CALL_SECRET", "s")
    with TestClient(main.app).websocket_connect("/voice/reference-stream") as ws:
        ws.send_json({"event": "start", "start": {"customParameters": {
            "token": sign_call_token({**GOOD, "purpose": "aval"}, "s")}}})
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()


def test_a_whole_call_runs_and_ends(monkeypatch):
    from tests.test_voice_secretary import FakeWS

    class EndingRunner:
        async def run_live(self, **_):
            if False:
                yield None
    states = []

    async def create(**k):
        states.append(k["state"])
    monkeypatch.setattr(bridge, "_session_service", SimpleNamespace(
        create_session=create, delete_session=lambda **k: asyncio.sleep(0)))
    call = bridge.TwilioCall(FakeWS([]), GOOD, stream_sid="MZ1", call_sid="CA9", runner=EndingRunner())
    result = asyncio.run(asyncio.wait_for(call.run(), 5))
    assert (result.endedBy, result.referenceId) == ("model_closed", 5)
    assert states[0]["reference_name"] == "Ana Hernández López"


# ── WhatsApp ──
BODY = {"companyId": 1008, "referenceId": 5, "firstName": "Ana", "applicantName": "Luis Ramírez"}


@pytest.fixture
def chat(monkeypatch):
    import main
    monkeypatch.setattr(settings, "WORKER_KEY", "k")
    client = TestClient(main.app)
    return lambda message, key="k": client.post("/support/whatsapp-reference", json={**BODY, "message": message},
                                                headers={"X-Worker-Key": key})


def test_whatsapp_needs_the_worker_key(chat, monkeypatch):
    assert chat("hola", key="x").status_code == 401
    monkeypatch.setattr(settings, "WORKER_KEY", "")
    assert chat("hola").status_code == 503


def test_a_stop_or_a_plain_denial_never_reaches_the_model(chat, monkeypatch):
    monkeypatch.setattr(whatsapp_reference, "_runner", None)
    assert chat("ya no me escriban").json()["answer"] == "OPTED_OUT"
    assert chat("No lo conozco").json()["answer"] == "DOES_NOT_KNOW"
    assert chat("Sí, lo conozco, pero no quiero decir cómo").json()["answer"] == "REFUSED"


@pytest.mark.parametrize("text,passed", [
    ("Sí", False), ("Sí, lo conozco", False), ("Sí, lo conozco. ¿Cuál es su horario?", False),
    ("Prefiero no responder", False), ("¿cuál es su horario de atención?", True), ("a qué hora abren", True)])
def test_other_topic_reads_the_same_message_and_never_takes_an_answer_away(text, passed):
    c = SimpleNamespace(state={"reference_message": text})
    assert wa_agent.other_topic(c)["passed"] is passed
    assert bool(c.state.get("reference_other_topic")) is passed


def test_a_second_call_in_the_same_turn_records_nothing():
    c = SimpleNamespace(state={"reference_message": "es mi hermano, trabajamos juntos"})
    assert wa_agent.record_reference_answer(K, "FAMILY", c) == {"recorded": True}
    first = dict(c.state["pending_action"])
    assert wa_agent.record_reference_answer(K, "WORK", c)["recorded"] is False
    assert wa_agent.other_topic(c)["passed"] is False
    assert c.state["pending_action"] == first


# ── Whole chats: the real route, ADK runner, tools and session; only the model is scripted ──
class ScriptedModel(BaseLlm):
    """Always tries to record what `plan` says for the message, `times` times at once; then writes a reply."""
    plan: dict = {}
    times: int = 1
    delay: float = 0.0

    async def generate_content_async(self, llm_request, stream=False):
        await asyncio.sleep(self.delay)
        last = llm_request.contents[-1].parts[-1]
        if last.function_response:
            yield LlmResponse(content=types.Content(role="model", parts=[types.Part(text="respuesta")]))
            return
        answer, relationship = self.plan.get(last.text.split("\n")[0], (K, "OTHER"))
        call = {"answer": answer, "relationship": relationship}
        yield LlmResponse(content=types.Content(role="model", parts=[
            types.Part(function_call=types.FunctionCall(name="record_reference_answer", args=call))
            for _ in range(self.times)]))


@pytest.fixture
def scripted(chat, monkeypatch):
    def build(reference_id, plan, **options):
        model = ScriptedModel(model="scripted", plan=plan, **options)
        monkeypatch.setattr(whatsapp_reference, "_runner", Runner(
            agent=wa_agent.reference_whatsapp_agent.clone(update={"model": model}), app_name=whatsapp_reference.APP_NAME,
            session_service=whatsapp_reference._session_service))

        def send(message):
            req = WhatsAppReferenceRequest(**{**BODY, "referenceId": reference_id, "message": message})
            return whatsapp_reference.whatsapp_reference(req)
        return send
    return build


def final(r):
    return r.answer, r.relationship


def test_yes_then_how(scripted):
    send = scripted(101, {"es mi hermano": (K, "FAMILY")})

    async def run():
        assert (await send("Sí, lo conozco")).answer == "PENDING"
        assert final(await send("es mi hermano")) == (K, "FAMILY")
    asyncio.run(run())


def test_an_old_message_never_changes_a_later_answer(scripted):
    send = scripted(102, {"ah sí, es mi prima": (K, "FAMILY")})

    async def run():
        assert (await send("¿quién? creo que no la conozco?")).answer == "PENDING"
        assert final(await send("ah sí, es mi prima")) == (K, "FAMILY")
    asyncio.run(run())


def test_taking_back_a_yes_is_asked_then_recorded(scripted):
    send = scripted(103, {"no la conozco": (D, ""), "de verdad no la conozco": (D, "")})

    async def run():
        assert (await send("sí la conozco")).answer == "PENDING"
        assert (await send("no la conozco")).answer == "PENDING"          # contradicts: asked once
        assert final(await send("de verdad no la conozco")) == (D, None)
    asyncio.run(run())


def test_a_duplicated_tool_call_is_one_answer(scripted):
    send = scripted(104, {"es mi vecina": (K, "NEIGHBOR")}, times=3)
    assert final(asyncio.run(send("es mi vecina"))) == (K, "NEIGHBOR")


def test_a_retry_after_the_backend_lost_the_answer_is_answered_again(scripted):
    """The backend still has the reference open: the chat must not stay stuck on "already recorded"."""
    send = scripted(105, {"es mi vecina": (K, "NEIGHBOR")})

    async def run():
        for _ in range(2):
            assert final(await send("es mi vecina")) == (K, "NEIGHBOR")
    asyncio.run(run())


def test_messages_sent_together_run_in_order_and_leave_nothing_behind(scripted):
    send = scripted(106, {"es mi prima": (K, "FAMILY")}, delay=0.02)

    async def run():
        return await asyncio.gather(send("sí la conozco"), send("es mi prima"))
    first, second = asyncio.run(run())
    assert (first.answer, final(second)) == ("PENDING", (K, "FAMILY"))
    assert whatsapp_reference._turns == {}


def test_a_stop_does_not_wait_for_another_message(scripted):
    send = scripted(107, {}, delay=0.2)

    async def run():
        slow = asyncio.create_task(send("sí"))
        await asyncio.sleep(0.02)
        stop = await asyncio.wait_for(send("ya no me escriban"), 0.1)
        await slow
        return stop
    assert asyncio.run(run()).answer == O


def test_a_chat_resumed_after_days_starts_clean(scripted, monkeypatch):
    send = scripted(108, {"no la conozco": (D, "")})
    asyncio.run(send("sí la conozco"))
    later = whatsapp_reference.time.time() + whatsapp_reference._IDLE_SECONDS + 60
    monkeypatch.setattr(whatsapp_reference, "time", SimpleNamespace(time=lambda: later))
    assert final(asyncio.run(send("no la conozco"))) == (D, None)      # the old "sí" is gone: no contradiction
