"""Gemini failures on the WhatsApp route: the reason reaches the backend as a code."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from google.genai.errors import ClientError, ServerError  # noqa: E402

from modules import agent_runtime, whatsapp_conversation  # noqa: E402
from tools.model_errors import model_error_code  # noqa: E402
from tests.worker_client import worker_client  # noqa: E402


def _error(http, message, status="X"):
    cls = ServerError if http >= 500 else ClientError
    return cls(http, {"error": {"code": http, "message": message, "status": status}})


@pytest.mark.parametrize("http, message, expected", [
    # The real answer of the 2026-12-15 outage.
    (402, "Your prepayment credits are depleted. Please go to AI Studio at https://aistudio.google.com/projects", "model_no_credit"),
    (429, "Your prepayment credits are depleted. Please go to AI Studio to manage your billing.", "model_no_credit"),
    (429, "Your project has exceeded its monthly spending cap.", "model_no_credit"),
    (403, "This API method requires billing to be enabled.", "model_no_credit"),
    # Google uses this same text for a plain rate limit: not proof of an empty balance.
    (429, "You exceeded your current quota, please check your plan and billing details.", "model_quota"),
    (400, "API key not valid. Please pass a valid API key.", "model_key"),
    (403, "Permission denied.", "model_key"),
    (400, "Invalid argument.", "model_unavailable"),
    (503, "The model is overloaded.", "model_unavailable"),
])
def test_reason(http, message, expected):
    assert model_error_code(_error(http, message)) == expected


def test_route_answers_503_with_the_reason_and_never_logs_googles_text(monkeypatch, caplog):
    import main

    async def failing_run(**_):
        raise _error(429, "Your prepayment credits are depleted. api_key:SECRET", "RESOURCE_EXHAUSTED")
        yield

    async def fake_topic(message, previous_reply):
        return {"topic": None, "outcome": None}

    monkeypatch.setattr(agent_runtime._whatsapp_reservations_runner, "run_async", failing_run)
    monkeypatch.setattr(whatsapp_conversation, "_classify_whatsapp_message", fake_topic)
    monkeypatch.setattr(whatsapp_conversation, "fetch_active_notices", lambda *a: [])
    resp = worker_client(monkeypatch).post("/support/whatsapp-reservations", json={
        "companyId": 1, "phone": "+520000000077", "message": "hola"})
    assert resp.status_code == 503
    assert resp.json() == {"detail": {"code": "model_no_credit"}}
    assert "model_no_credit" in caplog.text and "SECRET" not in caplog.text


@pytest.mark.parametrize("http, calls", [(503, 2), (429, 1)])
def test_only_a_passing_failure_is_retried(monkeypatch, http, calls):
    """Through the real Gemini client, with only the HTTP transport faked."""
    import asyncio

    import httpx
    from google.adk.models.llm_request import LlmRequest
    from google.genai import types
    from google.genai.errors import APIError
    from tools.model_errors import gemini_with_retry

    seen = []

    async def send(self, request, **_):
        seen.append(request.url.path)
        return httpx.Response(http, request=request, json={"error": {"code": http, "message": "x", "status": "X"}})

    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    monkeypatch.setattr("google.genai._api_client.has_aiohttp", False)

    async def run():
        req = LlmRequest(model="gemini-2.5-flash", contents=[types.Content(role="user", parts=[types.Part(text="hola")])])
        async for _ in gemini_with_retry("gemini-2.5-flash").generate_content_async(req):
            pass

    with pytest.raises(APIError):
        asyncio.run(run())
    assert len(seen) == calls
