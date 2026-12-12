"""Aval calls: identity, order, evidence of a "sí", gates. No network, no model."""
import asyncio
from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from agents.aval_voice import agent, live_state, rules
from retrieval.contracts import CONTRACTS
from voice import aval_bridge as bridge
from routes_ import voice as voice_routes
from voice.call_token import sign_call_token

TEN_AM = datetime(2026, 11, 23, 10)     # Monday
GOOD = {"purpose": "aval", "guarantorId": 7, "companyName": "P", "guarantorName": "Ana Hernández López",
        "applicantName": "Luis Ramírez", "relationship": "Familiar", "applicantConfirmedNotice": True,
        "contactsToday": 0, "optedOut": False}


def ctx(**state):
    return SimpleNamespace(state={"aval_guarantor_name": "Ana Hernández López", "aval_applicant_name": "Luis Ramírez",
                                  "aval_declared_relationship": "Familiar", **state})


def rec(c, question, answer, said):
    """The model's call only: nothing is heard on the line."""
    return asyncio.run(agent.record_answer(question, answer, said, c))


def say(c, question, answer, said):
    """The person says `said` on a live call (the bridge hears it), then the model records `answer`."""
    live_state.add_customer_text("t", f" {said} ")
    return rec(c, question, answer, said)


def identify(c, said):
    live_state.add_customer_text("t", f" {said} ")
    return asyncio.run(agent.confirm_guarantor_identity(said, c))


@pytest.fixture
def live(monkeypatch):
    live_state.register("t")
    monkeypatch.setattr(live_state, "session_id_of", lambda c: "t")
    monkeypatch.setattr(agent, "_TRANSCRIPT_WAIT_S", 0.0)
    yield "t"
    live_state.unregister("t")


@pytest.mark.parametrize("heard,ok", [
    ("Ana Hernández López", True), ("sí, soy ana hernandes", True), ("Sí, soy yo", False), ("Ana", False),
    ("no, Ana Hernández no está", False), ("Pedro Hernández", False), ("<noise>", False)])
def test_identity_needs_first_name_and_surname(heard, ok):
    assert rules.says_full_name(heard, "Ana Hernández López") is ok


@pytest.mark.parametrize("heard,ok", [
    ("Sí, claro", True), ("sí acepto", True), ("de acuerdo", True), ("no", False), ("sí, pero depende", False),
    ("lo tengo que pensar", False), ("creo que sí", False), ("<noise>", False), ("", False), ("¿cuánto es?", False),
    ("sí, me están presionando", False)])
def test_clear_yes(heard, ok):
    assert rules.clear_yes(heard) is ok


@pytest.mark.parametrize("declared,heard,out", [
    ("Familiar", "sí, es mi hermano", "MATCH"), ("Familiar", "es mi vecino", "DIFFERENT"),
    ("Trabajo", "somos compañeros de trabajo", "MATCH"), ("Amistad", "lo conozco", "UNCLEAR"),
    ("Familiar", "sí, es mi cuñado", "MATCH"), ("Trabajo", "somos compañeros", "MATCH"),     # ñ never matched
    ("Otra", "es mi amigo", "NOT_COMPARED"), (None, "es mi amigo", "NOT_COMPARED")])
def test_relationship(declared, heard, out):
    assert rules.relationship_check(declared, heard) == out


@pytest.mark.parametrize("heard,stop", [
    ("ya no me llamen", True), ("no me vuelvan a llamar", True), ("dejen de molestar", True),
    ("no, me llamo Ana", False), ("no me han llamado", False), ("sí, llámenme mañana", False)])
def test_stop(heard, stop):
    assert rules.asks_to_stop(heard) is stop


def test_nothing_is_told_or_recorded_before_identity(live):
    c = ctx()
    assert say(c, "relationship", "yes", "es mi hermano")["recorded"] is False
    out = identify(c, "sí soy yo")
    assert not out["confirmed"] and "Luis" not in str(out)
    assert "Luis Ramírez" in identify(c, "Ana Hernández")["say"]


def test_order_is_enforced_and_full_call_accepts(live):
    c = ctx(voice_identity_confirmed=True)
    assert "first" in rec(c, "decision", "yes", "sí acepto")["error"]
    assert "first" in rec(c, "understands", "yes", "sí")["error"]
    assert "no le obliga" in say(c, "relationship", "yes", "sí, es mi hermano")["say"]
    assert say(c, "understands", "yes", "sí, queda claro")["say"] == rules.SAY_DECISION
    said = say(c, "decision", "yes", "sí, acepto")["say"]
    assert "registrada su respuesta afirmativa" in said and "no lo convierte en aval" in said
    assert "confirmad" not in said    # the call records interest; it never "confirms" a guarantee
    p = c.state["pending_action"]
    assert p["fields"] == {"outcome": "ACCEPTS", "knowsApplicant": "yes", "relationshipCheck": "MATCH",
                           "understandsObligation": "yes"}
    assert CONTRACTS["GUARANTOR_CALL_RESULT"].validate(p["fields"]) == []
    say(c, "decision", "no", "mejor no")                         # changed their mind
    assert c.state["pending_action"]["fields"]["outcome"] == "DECLINES"


@pytest.mark.parametrize("steps,outcome", [
    ([("decision", "no", "no quiero ser su aval")], "DECLINES"),
    ([("relationship", "no", "no lo conozco")], "DOES_NOT_KNOW_APPLICANT"),
    ([("relationship", "yes", "mi hermano"), ("understands", "no", "no"), ("understands", "no", "no")], "UNSURE"),
    ([("relationship", "yes", "mi hermano"), ("understands", "yes", "sí"), ("decision", "no", "no")], "DECLINES"),
    ([("relationship", "yes", "mi hermano"), ("understands", "yes", "sí"), ("decision", "unsure", "lo pienso")], "UNSURE")])
def test_other_outcomes(live, steps, outcome):
    c = ctx(voice_identity_confirmed=True)
    for s in steps:
        say(c, *s)
    assert c.state["pending_action"]["fields"]["outcome"] == outcome


def test_the_models_yes_is_not_evidence(live):
    """The bridge heard an earlier sí and then noise: the model's "yes" is UNSURE."""
    c = ctx(voice_identity_confirmed=True, aval_answers={"relationship": "yes", "understands": "yes"})
    live_state.add_customer_text(live, "Sí, queda claro")
    live_state.mark_question(live)
    live_state.mark_agent_turn_end(live)
    assert rec(c, "decision", "yes", "sí acepto").get("retry")
    assert "Repite" in rec(c, "decision", "yes", "sí acepto")["error"]
    rec(c, "decision", "yes", "sí acepto")
    assert c.state["pending_action"]["fields"]["outcome"] == "UNSURE"


def test_a_heard_yes_after_the_question_counts(live):
    c = ctx(voice_identity_confirmed=True, aval_answers={"relationship": "yes", "understands": "yes"})
    live_state.mark_question(live)
    live_state.add_customer_text(live, "Sí, de acuerdo")
    rec(c, "decision", "yes", "x")
    assert c.state["pending_action"]["fields"]["outcome"] == "ACCEPTS"


def test_hang_up_is_held_once_when_nothing_was_recorded():
    c = ctx(voice_identity_confirmed=True)
    assert agent.end_call(c)["ending"] is False
    assert agent.end_call(c) == {"ending": True}
    assert agent.end_call(ctx())["ending"] is True


def test_call_refusals():
    assert bridge.refusal(GOOD, TEN_AM) is None
    for bad in ({"purpose": "collections"}, {"guarantorId": None}, {"guarantorId": True}, {"guarantorName": "Ana"},
                {"applicantName": None}, {"companyName": ""}, {"applicantConfirmedNotice": False},
                {"contactsToday": None}, {"contactsToday": 1}, {"optedOut": None}, {"optedOut": True}):
        assert bridge.refusal({**GOOD, **bad}, TEN_AM), bad
    assert bridge.refusal(GOOD, datetime(2026, 11, 22, 10)) == "sunday"


def test_context_hides_everything_but_the_first_name():
    text = str(bridge.build_call_context(GOOD, TEN_AM)).lower()
    assert "asistente virtual" in text and "grabada" not in text
    assert not any(w in text for w in ("hernández", "luis", "ramírez", "préstamo", "aval", "familiar"))


def test_outcomes_after_the_call():
    def run(text, proposals=(), confirmed=True, tools=()):
        r = bridge.CallResult("s", 1, 2, 3, identityConfirmed=confirmed, proposals=list(proposals),
                              toolTrace=[{"tool": t} for t in tools],
                              transcript=[{"speaker": "customer", "text": text}])
        bridge.ensure_outcome(r)
        return r
    accept = {"capability": "GUARANTOR_CALL_RESULT", "fields": {"outcome": "ACCEPTS"}}
    human = {"capability": "REQUEST_HUMAN", "fields": {"reason": "x"}}
    assert run("sí", [accept]).outcome is accept
    assert run("sí", [accept, human]).outcome is None
    assert run("ya no me llamen", [accept]).proposals[0]["fields"]["reason"] == "pide no ser contactado"
    assert run("hola").proposals[0]["capability"] == "REQUEST_HUMAN"
    assert run("número equivocado", confirmed=False).proposals[0]["fields"]["reason"] == "número equivocado"
    assert run("x", confirmed=False, tools=["confirm_guarantor_identity"]).proposals
    assert run("buzón", confirmed=False).proposals == []
    assert "Ana" not in str(run("soy Ana", [accept]).safe_summary())


@pytest.mark.parametrize("secret", [None, "aval-secret"])
def test_other_agents_token_or_no_secret_is_refused(monkeypatch, secret):
    monkeypatch.delenv("TWILIO_AUTH_TOKEN", raising=False)
    monkeypatch.delenv("AVAL_CALL_SECRET", raising=False)
    monkeypatch.delenv("VOICE_CALL_SECRET", raising=False)
    if secret:
        monkeypatch.setenv("AVAL_CALL_SECRET", secret)
    app = FastAPI()
    app.include_router(voice_routes.router)
    with TestClient(app).websocket_connect("/voice/aval-stream") as ws:
        ws.send_json({"event": "start", "start": {"customParameters": {
            "token": sign_call_token({**GOOD, "companyId": 1008, "clientId": 5}, "collections-secret")}}})
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()


def test_separate_agent_mounted_in_main():
    import main
    assert bridge._runner.agent.name == "aval_voice_agent"
    with TestClient(main.app).websocket_connect("/voice/aval-stream") as ws:
        ws.send_json({"event": "start", "start": {}})
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()


def test_tool_calls_are_delivered_before_the_turn_ends():
    """Gemini waits for the tool response before turn_complete: holding the call deadlocks."""
    from google.genai import types
    from voice.live_tools import deliver_tool_calls_now
    answered = asyncio.Event()

    class Session:
        async def receive(self):
            yield types.LiveServerMessage(tool_call=types.LiveServerToolCall(
                function_calls=[types.FunctionCall(id="1", name="end_call", args={})]))
            await answered.wait()
            yield types.LiveServerMessage(server_content=types.LiveServerContent(turn_complete=True))

    class Connection:
        _gemini_session = Session()

        async def receive(self):
            async for m in self._gemini_session.receive():
                assert m.tool_call is None
                if m.server_content:
                    yield "turn_complete"

    async def run():
        out = []
        async for r in deliver_tool_calls_now(Connection()).receive():
            out.append(r)
            answered.set()
        return out
    out = asyncio.run(asyncio.wait_for(run(), 5))
    assert out[0].content.parts[0].function_call.name == "end_call" and out[1] == "turn_complete"


def test_the_result_goes_to_the_backend_with_ids_only(monkeypatch):
    from config import settings
    sent = []
    monkeypatch.setattr(settings, "WORKER_KEY", "k")
    monkeypatch.setattr(settings, "SMARTLOANS_BACKEND_URL", "https://backend.test")
    monkeypatch.setattr(bridge.threading, "Thread", lambda target, daemon: SimpleNamespace(start=target))
    import httpx
    monkeypatch.setattr(httpx, "post", lambda url, json, headers, timeout: sent.append((url, json, headers))
                        or SimpleNamespace(status_code=200))
    result = bridge.CallResult(callSid="CA1", companyId=1008, clientId=5457, guarantorId=7,
                               identityConfirmed=True, transcript=[{"speaker": "customer", "text": "Ana Pérez, sí"}],
                               proposals=[{"capability": "GUARANTOR_CALL_RESULT", "fields": {"outcome": "ACCEPTS"}}])
    assert bridge.report_to_backend in bridge.RESULT_HOOKS
    bridge.report_to_backend(result)
    (url, body, headers), = sent
    assert url == "https://backend.test/credit-assessment/guarantor-call-result"
    assert headers == {"X-Worker-Key": "k"}
    row = body["guarantorCall"][0]
    assert {k: row[k] for k in ("companyId", "guarantorId", "callSid", "outcome", "identityConfirmed")} == \
        {"companyId": 1008, "guarantorId": 7, "callSid": "CA1", "outcome": "ACCEPTS", "identityConfirmed": True}
    # The transcript goes to the backend (stored encrypted there); the summary carries no text.
    assert row["transcript"] == [{"speaker": "customer", "text": "Ana Pérez, sí"}]
    assert "Ana" not in str(row["summary"]) and row["summary"]["endedBy"] == ""
    # A person must review it (REQUEST_HUMAN) → no outcome; without a worker key nothing is sent.
    sent.clear()
    bridge.report_to_backend(bridge.CallResult(callSid="CA2", companyId=1008, clientId=5457, guarantorId=7,
                                               proposals=[{"capability": "REQUEST_HUMAN"}]))
    assert sent[0][1]["guarantorCall"][0]["outcome"] is None
    monkeypatch.setattr(settings, "WORKER_KEY", "")
    sent.clear()
    bridge.report_to_backend(result)
    assert sent == []


def test_the_secretary_secret_is_reused_and_the_purpose_still_guards(monkeypatch):
    monkeypatch.delenv("AVAL_CALL_SECRET", raising=False)
    monkeypatch.setenv("VOICE_CALL_SECRET", "secretary-secret")
    assert bridge.aval_call_secret() == "secretary-secret"
    monkeypatch.setenv("AVAL_CALL_SECRET", "own")
    assert bridge.aval_call_secret() == "own"
    # A secretary token (no purpose "aval") is refused even with the same secret.
    assert bridge.refusal({"companyId": 1008, "clientId": 5}, datetime(2026, 11, 27, 10, 0)) == "not_an_aval_token"


def test_the_obligation_names_the_physical_guarantee_document():
    said = rules.say_obligation("Luis")
    assert "firmar el documento de garantía en el enlace" in said and "no le obliga a pagar" in said
    assert "aparte" not in said


def test_the_transcript_sent_to_the_backend_is_capped():
    long = [{"speaker": "agent", "text": "x" * 5000}] * 500
    capped = bridge.transcript_for_backend(long)
    assert len(capped) == bridge.TRANSCRIPT_MAX_TURNS
    assert all(len(t["text"]) == bridge.TRANSCRIPT_MAX_CHARS for t in capped)


def test_the_voice_loggers_log_info():
    import logging
    import main  # noqa: F401 — configures logging
    assert logging.getLogger("voice.aval_bridge").isEnabledFor(logging.INFO)
    assert not logging.getLogger("httpx").isEnabledFor(logging.INFO)


def test_a_live_session_that_ends_by_itself_is_reported_as_model_closed(monkeypatch):
    """The 2026-11-28 call dropped mid-sentence with no error logged: name that case."""
    from tests.test_voice_secretary import FakeWS

    class EndingRunner:
        async def run_live(self, **_):
            if False:
                yield None   # an async generator that ends at once, like a closed Gemini session

    monkeypatch.setattr(bridge, "_session_service", SimpleNamespace(
        create_session=lambda **k: asyncio.sleep(0), delete_session=lambda **k: asyncio.sleep(0)))
    payload = {**GOOD, "companyId": 1008, "clientId": 5457}
    call = bridge.TwilioCall(FakeWS([]), payload, stream_sid="MZ1", call_sid="CA9", runner=EndingRunner())
    result = asyncio.run(asyncio.wait_for(call.run(), 5))
    assert result.endedBy == "model_closed"



# ── Review 2026-11-28: the model's answer is recorded only with evidence of what the person said ──
def _outcome(c):
    return (c.state.get("pending_action") or {}).get("fields", {}).get("outcome")


def _until_recorded(c, question, answer, said=None):
    """The model insists 3 times (wait, ask again, record): what ends up recorded."""
    for _ in range(3):
        out = say(c, question, answer, said) if said is not None else rec(c, question, answer, "sí, acepto")
        if out.get("recorded"):
            return out
    return out


def test_outside_a_live_call_the_models_yes_is_never_evidence():
    c = ctx(voice_identity_confirmed=True, aval_answers={"relationship": "yes", "understands": "yes"})
    _until_recorded(c, "decision", "yes")
    assert _outcome(c) == "UNSURE"
    assert asyncio.run(agent.confirm_guarantor_identity("Ana Hernández López", ctx()))["confirmed"] is False


def test_silence_with_a_models_yes_is_unsure(live):
    c = ctx(voice_identity_confirmed=True, aval_answers={"relationship": "yes", "understands": "yes"})
    live_state.mark_question(live)
    _until_recorded(c, "decision", "yes")
    assert _outcome(c) == "UNSURE"


@pytest.mark.parametrize("heard,model,expected", [
    ("Sí, estoy de acuerdo", "no", "UNSURE"),     # a yes is never recorded as a refusal
    ("No, gracias", "yes", "UNSURE"),             # a refusal is never recorded as a yes
    ("No sé, no estoy segura", "no", "UNSURE"),   # doubt is not a refusal
    ("No, mejor no", "no", "DECLINES"),
    ("Sí, de acuerdo", "yes", "ACCEPTS")])
def test_the_decision_must_match_what_was_said(live, heard, model, expected):
    c = ctx(voice_identity_confirmed=True, aval_answers={"relationship": "yes", "understands": "yes"})
    live_state.mark_question(live)
    _until_recorded(c, "decision", model, heard)
    assert _outcome(c) == expected


def test_not_knowing_the_applicant_never_continues(live):
    c = ctx(voice_identity_confirmed=True)
    live_state.mark_question(live)
    out = _until_recorded(c, "relationship", "yes", "No lo conozco")
    assert _outcome(c) == "UNSURE" and "no le obliga" not in str(out)
    c = ctx(voice_identity_confirmed=True)
    say(c, "relationship", "no", "no lo conozco")
    assert _outcome(c) == "DOES_NOT_KNOW_APPLICANT"


def test_the_relationship_comes_from_what_was_heard_not_the_model(live):
    c = ctx(voice_identity_confirmed=True)
    live_state.add_customer_text(live, "es mi vecino")
    rec(c, "relationship", "yes", "es mi hermano")       # the model says "hermano"
    assert c.state["aval_relationship"] == "DIFFERENT"


@pytest.mark.parametrize("heard,no", [("no", True), ("mejor no", True), ("no quiero", True), ("nunca", True),
                                      ("no sé", False), ("no estoy seguro", False), ("sí", False), ("", False)])
def test_clear_no(heard, no):
    assert rules.clear_no(heard) is no


@pytest.mark.parametrize("heard, ok", [
    ("Nallely Osuna", True),
    ("Nayeli Osuna", True),             # prod 2026-12-09: speech-to-text spells "Nallely" as "Nayeli"
    ("Soy Nayely Ozuna López", True),   # y/ll, z/s, a third word
    ("Nayeli", False),                  # first name alone is never enough
    ("Ana Osuna", False),               # another first name
    ("Nayeli Pérez", False),            # another surname
    ("No soy Nayeli Osuna", False),
])
def test_full_name_is_compared_by_how_it_sounds(heard, ok):
    assert rules.says_full_name(heard, "Nallely Osuna") is ok


@pytest.mark.parametrize("a, b", [("Guillermo", "Giyermo"), ("Héctor", "Ector"), ("Cecilia", "Sesilia"),
                                  ("Chávez", "Chabes"), ("Enrique", "Enrike")])
def test_spanish_spellings_sound_the_same(a, b):
    assert rules.sounds(rules.words(a)[0]) == rules.sounds(rules.words(b)[0])


# ── Review 2026-12-09 ──────────────────────────────────────────────────

@pytest.mark.parametrize("heard, consent", [
    ("Sí, acepto continuar", True), ("Sí", True), ("De acuerdo", True), ("Claro que sí", True),
    ("Entendido", False), ("Entiendo", False), ("Ok", False), ("Perfecto", False),   # acknowledge only
    ("Sí, pero lo tengo que pensar", False), ("No estoy seguro", False), ("No acepto", False),
])
def test_consent_needs_an_explicit_yes(heard, consent):
    assert rules.clear_accept(heard) is consent


def test_understanding_still_accepts_entiendo():
    assert rules.clear_yes("Sí, entiendo") and rules.clear_yes("Entendido")


@pytest.mark.parametrize("a, b, same", [("Peña", "Pena", False), ("Muñoz", "Munoz", False),
                                        ("Carro", "Caro", False), ("Nallely", "Nayeli", True)])
def test_sounds_keeps_n_tilde_and_rr(a, b, same):
    assert (rules.sounds(rules.words(a)[0]) == rules.sounds(rules.words(b)[0])) is same


def test_words_keeps_n_tilde():
    assert rules.words("María PEÑA Muñoz") == ["maria", "peña", "muñoz"]


@pytest.mark.parametrize("heard, result", [
    ("No soy su familiar, soy su vecino", "DIFFERENT"),
    ("No es mi familiar", "DIFFERENT"),
    ("Soy su familiar, es mi hermana", "MATCH"),
    ("Es mi vecina", "DIFFERENT"),
    ("Sí la conozco", "UNCLEAR"),
])
def test_relationship_handles_a_denied_relation(heard, result):
    assert rules.relationship_check("Familiar", heard) == result


def test_transcript_pieces_are_read_joined_and_spaced():
    from agents.aval_voice import live_state
    live_state.register("t-pieces")
    try:
        for piece in ("Na", "yeli", "Osuna"):          # a fragment, then a word without its space
            live_state.add_customer_text("t-pieces", piece)
        assert live_state.customer_text_since("t-pieces", 0.0) == "NayeliOsuna"
        assert live_state.customer_text_since("t-pieces", 0.0, sep=" ") == "Na yeli Osuna"
        assert rules.says_full_name("Nayeli Osuna", "Nallely Osuna")
    finally:
        live_state.unregister("t-pieces")


@pytest.mark.parametrize("title, opening_ends", [
    ("MRS", "¿Hablo con la señora Ana?"), ("MR", "¿Hablo con el señor Ana?"),
    ("NEUTRAL", "¿Hablo con Ana?"), (None, "¿Hablo con Ana?"), ("DR", "¿Hablo con Ana?"),
])
def test_the_opening_uses_the_chosen_form_of_address(title, opening_ends):
    from voice import aval_bridge as bridge
    ctx = bridge.build_call_context({**GOOD, "guarantorName": "Ana Pérez López", "preferredTitle": title}, TEN_AM)
    assert ctx["opening"].endswith(opening_ends)
    assert ctx["preferredTitle"] == (title if title in ("MR", "MRS", "NEUTRAL") else "NEUTRAL")
    assert "pérez" not in str(ctx).lower()          # still never the surname before identity


def test_prompt_never_guesses_the_title_and_needs_an_explicit_yes():
    from agents.aval_voice.prompt import INSTRUCTION, PROMPT_VERSION
    assert PROMPT_VERSION == "aval_voice_v1.5"
    assert "Never guess it from the name or the voice" in INSTRUCTION
    assert "Only an explicit yes" in INSTRUCTION

