"""
Per-request agent sessions are deleted after the run (modules/agent_runtime._one_turn_session).

They used to stay in InMemorySessionService for the life of the process with all their
events — INE photos, face photos and presence video included. Runners are mocked: no LLM
call, no backend call.
"""
import base64
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import main  # noqa: E402
from modules import agent_runtime  # noqa: E402
from modules import help_videos  # noqa: E402
from modules import loans  # noqa: E402
from tests.worker_client import worker_client  # noqa: E402

IMG = base64.b64encode(b"\x89PNG fake image bytes").decode()

# (path, body, runner attribute, app_name)
ENDPOINTS = [
    ("/negotiate", {"conversationId": 1, "borrowerId": 2, "companyId": 1, "message": "hola"},
     "_negotiate_runner", "loan_agents"),
    ("/negotiate", {"conversationId": 1, "borrowerId": 2, "companyId": 1, "message": "hola", "topic": "account"},
     "_support_runner", "loan_agents_support"),
    ("/analyze-proposal", {"borrowerId": 2, "companyId": 1, "requestedAmount": 500, "requestedRate": 10,
                           "requestedTermMonths": 3},
     "_analysis_runner", "loan_agents_analysis"),
    ("/contract", {"conversationId": 1, "loanId": 2, "companyId": 1, "borrowerClientId": 3, "lenderClientId": 4},
     "_contract_runner", "loan_agents_contract"),
    ("/extract-id-fields", {"imageFrontBase64": IMG, "imageBackBase64": IMG},
     "_id_extraction_runner", "loan_agents_id"),
    ("/validate-face", {"front": {"base64": IMG}, "ineFront": {"base64": IMG}, "video": {"base64": IMG}},
     "_face_validation_runner", "loan_agents_face"),
    ("/validate-transfer-evidence", {"evidenceBase64": IMG, "expectedAmountMXN": 100, "expectedTransferDate": "2026-11-30",
                                     "expectedBeneficiaryName": "X"},
     "_evidence_runner", "loan_agents_evidence"),
    ("/transfers/extract-evidence", {"evidenceBase64": IMG}, "_transfer_extraction_runner", "loan_agents_transfer"),
    ("/cash-register/review-closeout", {"companyId": 1}, "_cash_register_runner", "loan_agents_cash_register"),
    ("/expenses/categorize", {"companyId": 1, "description": "jabón", "total": 10},
     "_expense_runner", "loan_agents_expense"),
    ("/clients/follow-up-suggestion", {"clientId": 3, "companyId": 1},
     "_client_followup_runner", "loan_agents_client_followup"),
    ("/orders/triage-summary", None, "_order_triage_runner", "loan_agents_order_triage"),
    ("/expenses/extract-ticket", {"ticketBase64": IMG}, "_ticket_extraction_runner", "loan_agents_ticket"),
    ("/products/extract-label", {"photos": [{"base64": IMG}]}, "_product_extraction_runner", "loan_agents_product"),
    ("/products/web-lookup", {"code": "123", "ticketName": "DETERGENTE"},
     "_product_web_lookup_runner", "loan_agents_product_web"),
]
IDS = [f"{p}:{r}" for p, _, r, _ in ENDPOINTS]


@pytest.fixture(autouse=True)
def _no_backend(monkeypatch):
    for name in ("get_credit_score", "get_available_credit"):
        monkeypatch.setattr(loans, name, lambda *_: {})
    monkeypatch.setattr(loans, "get_client_loans", lambda *_: [])
    monkeypatch.setattr(help_videos, "get_help_videos", lambda *_: [])


def _sessions(app_name):
    return agent_runtime._session_service.sessions.get(app_name, {})


@pytest.mark.parametrize("path,body,runner,app_name", ENDPOINTS, ids=IDS)
def test_session_is_gone_after_the_request(monkeypatch, path, body, runner, app_name):
    seen = []

    async def run_async(user_id, session_id, new_message, **_):
        # The session exists while the agent runs ...
        seen.append(session_id in _sessions(app_name).get(user_id, {}))
        return
        yield

    monkeypatch.setattr(getattr(agent_runtime, runner), "run_async", run_async)
    before = {u: set(s) for u, s in _sessions(app_name).items()}
    resp = worker_client(monkeypatch).post(path, json=body)
    assert resp.status_code == 200, resp.text
    assert seen == [True]
    # ... and neither it nor an empty entry for its user id is left afterwards.
    assert {u: set(s) for u, s in _sessions(app_name).items()} == before


@pytest.mark.parametrize("path,body,runner,app_name", ENDPOINTS, ids=IDS)
def test_session_is_gone_when_the_agent_fails(monkeypatch, path, body, runner, app_name):
    async def run_async(**_):
        raise RuntimeError("model down")
        yield

    monkeypatch.setattr(getattr(agent_runtime, runner), "run_async", run_async)
    before = {u: set(s) for u, s in _sessions(app_name).items()}
    resp = worker_client(monkeypatch, raise_server_exceptions=False).post(path, json=body)
    assert resp.status_code == 500
    assert {u: set(s) for u, s in _sessions(app_name).items()} == before


def test_result_left_in_state_still_reaches_the_response(monkeypatch):
    """The result is read before the session is deleted."""
    app_name = "loan_agents_contract"

    async def run_async(user_id, session_id, new_message, **_):
        stored = agent_runtime._session_service.sessions[app_name][user_id][session_id]
        stored.state["contract_result"] = json.dumps({"status": "created", "contractId": 99, "message": "ok"})
        return
        yield

    monkeypatch.setattr(agent_runtime._contract_runner, "run_async", run_async)
    resp = worker_client(monkeypatch).post("/contract", json={
        "conversationId": 1, "loanId": 2, "companyId": 1, "borrowerClientId": 3, "lenderClientId": 4})
    assert resp.json() == {"status": "created", "contractId": 99, "message": "ok"}
    assert _sessions(app_name) == {}


def test_persistent_chat_sessions_are_not_touched():
    """POS support and WhatsApp keep their history on purpose: they never use the helper."""
    for module in ("modules/pos_support.py", "modules/whatsapp_conversation.py"):
        assert "_one_turn_session" not in (Path(__file__).parent.parent / module).read_text(encoding="utf-8")
