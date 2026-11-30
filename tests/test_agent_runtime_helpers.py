"""modules/agent_runtime: _run_agent_once and _json_output (runner mocked, no LLM call)."""
import asyncio
import sys
from pathlib import Path

import pytest
from google.genai.types import Content, Part

sys.path.insert(0, str(Path(__file__).parent.parent))

from modules import agent_runtime  # noqa: E402
from modules.agent_runtime import _json_output, _run_agent_once  # noqa: E402

APP = "loan_agents_contract"
MSG = Content(role="user", parts=[Part(text="{}")])


@pytest.mark.parametrize("raw,parsed", [
    ('{"a": 1}', {"a": 1}),
    ('```json\n{"a": 1}\n```', {"a": 1}),     # fences Gemini adds despite the prompt
    ("no es json", {}),
    ("{}", {}),
    ({"a": 1}, {"a": 1}),                      # output_schema leaves a dict
    ("[1, 2]", [1, 2]),                        # not a dict: callers that need one check
])
def test_json_output(raw, parsed):
    assert _json_output({"k": raw}, "k") == (raw, parsed)


def test_json_output_missing_key_is_empty_object():
    assert _json_output({}, "k") == ("{}", {})


def _fake(monkeypatch, write=None):
    calls = []

    async def run_async(user_id, session_id, new_message, **_):
        calls.append((user_id, session_id, new_message))
        if write:
            agent_runtime._session_service.sessions[APP][user_id][session_id].state.update(write)
        return
        yield

    monkeypatch.setattr(agent_runtime._contract_runner, "run_async", run_async)
    return calls


def test_returns_this_runs_state_and_deletes_the_session(monkeypatch):
    calls = _fake(monkeypatch, write={"contract_result": '{"status": "ok"}'})
    state = asyncio.run(_run_agent_once(agent_runtime._contract_runner, app_name=APP, user_id="u-1",
                                        message=MSG, state={"contract_result": "{}"}))
    assert state["contract_result"] == '{"status": "ok"}'
    (user_id, session_id, message), = calls
    assert user_id == "u-1" and session_id and message is MSG
    assert "u-1" not in agent_runtime._session_service.sessions.get(APP, {})


def test_model_writing_nothing_leaves_the_seeded_default(monkeypatch):
    _fake(monkeypatch)
    state = asyncio.run(_run_agent_once(agent_runtime._contract_runner, app_name=APP, user_id="u-2",
                                        message=MSG, state={"contract_result": "{}"}))
    assert _json_output(state, "contract_result") == ("{}", {})


def test_each_run_gets_its_own_session(monkeypatch):
    calls = _fake(monkeypatch)
    for _ in range(2):
        asyncio.run(_run_agent_once(agent_runtime._contract_runner, app_name=APP, user_id="same",
                                    message=MSG, state={}))
    assert calls[0][1] != calls[1][1]


def test_explicit_session_id_is_used(monkeypatch):
    calls = _fake(monkeypatch)
    asyncio.run(_run_agent_once(agent_runtime._contract_runner, app_name=APP, user_id="u-3",
                                message=MSG, state={}, session_id="fixed-id"))
    assert calls[0][1] == "fixed-id"
