"""Endpoints only smartloans_backend calls need X-Worker-Key (modules/worker_auth.py). No LLM, no backend call."""
import pytest
from fastapi.testclient import TestClient

import main
from config import settings
from modules import loans, pos_support, whatsapp_conversation, whatsapp_insights
from tests.worker_client import KEY

CHAT = {"conversationId": 1, "companyId": 1, "message": "hola"}
# (path, valid body, module and function that must not run without the key, its answer)
ROUTES = [
    ("/negotiate", {**CHAT, "borrowerId": 2}, loans, "negotiate", {"reply": "ok"}),
    ("/contract", {"conversationId": 1, "loanId": 2, "companyId": 1, "borrowerClientId": 3, "lenderClientId": 4},
     loans, "contract", {"status": "created", "contractId": 9, "message": "ok"}),
    ("/support/pos-clients", CHAT, pos_support, "support_pos_clients", {"reply": "ok"}),
    ("/support/pos-income", CHAT, pos_support, "support_pos_income", {"reply": "ok"}),
    ("/support/pos-expenses", CHAT, pos_support, "support_pos_expenses", {"reply": "ok"}),
    ("/support/pos-accounting", CHAT, pos_support, "support_pos_accounting", {"reply": "ok"}),
    ("/support/pos-rewards", CHAT, pos_support, "support_pos_rewards", {"reply": "ok"}),
    ("/support/whatsapp-reservations", {"companyId": 1, "phone": "+520000000077", "message": "hola"},
     whatsapp_conversation, "support_whatsapp_reservations", {"reply": "ok"}),
    ("/support/whatsapp-insights", {"companyId": 1, "startDate": "2026-12-01", "endDate": "2026-12-31",
                                    "messages": ["hola"]},
     whatsapp_insights, "support_whatsapp_insights", {"summary": "ok"}),
]


@pytest.fixture(params=ROUTES, ids=[r[0] for r in ROUTES])
def call(request, monkeypatch):
    path, body, module, name, answer = request.param
    ran = []

    async def logic(_req):
        ran.append(path)
        return answer

    monkeypatch.setattr(module, name, logic)
    monkeypatch.setattr(settings, "WORKER_KEY", KEY)
    client = TestClient(main.app)

    def post(headers=None):
        status = client.post(path, json=body, headers=headers).status_code
        return status, bool(ran)
    return post


def test_the_right_key_is_served(call):
    assert call({"X-Worker-Key": KEY}) == (200, True)


@pytest.mark.parametrize("headers", [None, {"X-Worker-Key": ""}, {"X-Worker-Key": "wrong"},
                                     {"X-Worker-Key": KEY + "x"}, {"X-Worker-Key": "ñ".encode()}])
def test_a_missing_or_wrong_key_is_refused_before_any_work(call, headers):
    assert call(headers) == (401, False)


def test_without_a_configured_key_nothing_is_served(call, monkeypatch):
    monkeypatch.setattr(settings, "WORKER_KEY", "")
    assert call({"X-Worker-Key": ""}) == (503, False)
    assert call({"X-Worker-Key": KEY}) == (503, False)
