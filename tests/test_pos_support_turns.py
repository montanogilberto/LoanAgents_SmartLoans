"""
POS 'Soporte' replies and proposals come from THIS turn's events, not session state.

The session persists per conversationId, so state keeps the previous turn's reply and
proposal. The fake runner below writes state the way ADK does (output_key, the tool's
state_delta) so the stale values are really there. No LLM call, no backend call.
"""
import sys
from pathlib import Path

import pytest
from google.adk.events import Event, EventActions
from google.genai.types import Content, FunctionResponse, Part

sys.path.insert(0, str(Path(__file__).parent.parent))

import main  # noqa: E402
from modules import agent_runtime  # noqa: E402
from tests.worker_client import worker_client  # noqa: E402

PROPOSAL = {"capability": "CREATE_CLIENT", "fields": {"firstName": "Ana"}, "confirmationSummary": "Crear a Ana"}
FALLBACK = "No pude generar una respuesta en este momento. Intenta de nuevo."

# (path, runner, app_name, output_key, returns a proposal)
TOPICS = [
    ("/support/pos-clients", "_pos_clients_support_runner", "loan_agents_pos_clients_support", "pos_clients_support_reply", True),
    ("/support/pos-income", "_pos_income_support_runner", "loan_agents_pos_income_support", "pos_income_support_reply", True),
    ("/support/pos-expenses", "_pos_expenses_support_runner", "loan_agents_pos_expenses_support", "pos_expenses_support_reply", True),
    ("/support/pos-accounting", "_pos_accounting_support_runner", "loan_agents_pos_accounting_support", "pos_accounting_support_reply", False),
    ("/support/pos-rewards", "_pos_rewards_support_runner", "loan_agents_pos_rewards_support", "pos_rewards_support_reply", False),
]
IDS = [t[0] for t in TOPICS]
_conversation = iter(range(9000, 10000))


def _script(monkeypatch, runner, app_name, output_key, turns):
    """Each turn: {"text": str | None, "propose": bool}. Writes state like ADK would."""
    turns = iter(turns)

    async def run_async(user_id, session_id, new_message, **_):
        turn = next(turns)
        stored = agent_runtime._session_service.sessions[app_name][user_id][session_id]
        if turn.get("propose"):
            stored.state["pending_action"] = PROPOSAL
            yield Event(author="agent", actions=EventActions(state_delta={"pending_action": PROPOSAL}),
                        content=Content(role="user", parts=[Part(function_response=FunctionResponse(
                            name="propose_action", response={"proposed": True}))]))
        if turn.get("text") is not None:
            stored.state[output_key] = turn["text"]          # what output_key does
            yield Event(author="agent", content=Content(role="model", parts=[Part(text=turn["text"])]))
        else:
            yield Event(author="agent", content=Content(role="model", parts=[]))   # empty turn: state untouched

    monkeypatch.setattr(getattr(agent_runtime, runner), "run_async", run_async)


def _ask(client, path, conversation_id, message):
    body = {"conversationId": conversation_id, "companyId": 1, "message": message}
    return client.post(path, json=body).json()


@pytest.mark.parametrize("path,runner,app_name,output_key,proposes", TOPICS, ids=IDS)
def test_reply_is_this_turns_text(monkeypatch, path, runner, app_name, output_key, proposes):
    _script(monkeypatch, runner, app_name, output_key, [{"text": "  Hola, ¿en qué te ayudo?  "}])
    assert _ask(worker_client(monkeypatch), path, next(_conversation), "hola")["reply"] == "Hola, ¿en qué te ayudo?"


@pytest.mark.parametrize("path,runner,app_name,output_key,proposes", TOPICS, ids=IDS)
def test_empty_turn_never_resends_the_previous_reply(monkeypatch, path, runner, app_name, output_key, proposes):
    _script(monkeypatch, runner, app_name, output_key, [{"text": "Tienes 3 clientes nuevos."}, {"text": None}])
    c, conv = worker_client(monkeypatch), next(_conversation)
    assert _ask(c, path, conv, "¿cuántos clientes?")["reply"] == "Tienes 3 clientes nuevos."
    assert _ask(c, path, conv, "3")["reply"] == FALLBACK


@pytest.mark.parametrize("path,runner,app_name,output_key,proposes", [t for t in TOPICS if t[4]], ids=IDS[:3])
def test_proposal_is_returned_only_on_the_turn_that_made_it(monkeypatch, path, runner, app_name, output_key, proposes):
    _script(monkeypatch, runner, app_name, output_key, [
        {"text": "¿Confirmas que registre a Ana?", "propose": True},
        {"text": "Tienes 3 clientes nuevos."},
    ])
    c, conv = worker_client(monkeypatch), next(_conversation)
    first = _ask(c, path, conv, "registra a Ana")
    assert first["pendingAction"] == PROPOSAL
    second = _ask(c, path, conv, "¿cuántos clientes tengo?")
    assert second["reply"] == "Tienes 3 clientes nuevos." and second["pendingAction"] is None


def test_turns_still_share_the_conversation_session(monkeypatch):
    seen = []
    _script(monkeypatch, "_pos_clients_support_runner", "loan_agents_pos_clients_support",
            "pos_clients_support_reply", [{"text": "a"}, {"text": "b"}])
    real = agent_runtime._pos_clients_support_runner.run_async

    async def spy(user_id, session_id, new_message, **kw):
        seen.append(session_id)
        async for e in real(user_id=user_id, session_id=session_id, new_message=new_message, **kw):
            yield e

    monkeypatch.setattr(agent_runtime._pos_clients_support_runner, "run_async", spy)
    c, conv = worker_client(monkeypatch), next(_conversation)
    _ask(c, "/support/pos-clients", conv, "uno")
    _ask(c, "/support/pos-clients", conv, "dos")
    assert seen == [f"pos-clients-support-{conv}"] * 2
