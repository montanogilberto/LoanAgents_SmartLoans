"""One WhatsApp turn of a personal reference. smartloans_backend found them by the phone Meta verified and calls with
X-Worker-Key; it stores the answer. A stop, a refusal or "no lo conozco" is decided in code, without the model."""
from __future__ import annotations

import asyncio
import hmac
import json
import time
from contextlib import asynccontextmanager

from fastapi import Header, HTTPException
from google.genai.types import Content, Part

from agents.reference_voice import rules
from agents.reference_whatsapp import reference_whatsapp_agent
from config import settings
from metering import MeteredRunner
from modules.sessions import _drop_session, _get_or_create_pos_session, _session_service
from schemas.whatsapp import WhatsAppReferenceRequest, WhatsAppReferenceResponse

APP_NAME = "loan_agents_reference_whatsapp"
_IDLE_SECONDS = 48 * 60 * 60      # the time a reference has to answer before the next channel
# user_id → (lock, requests holding or waiting for it). In process, like the sessions.
_turns: dict[str, tuple[asyncio.Lock, int]] = {}

_runner = MeteredRunner(agent=reference_whatsapp_agent, app_name=APP_NAME, session_service=_session_service)


def authorized(x_worker_key: str = Header(default="")) -> None:
    if not settings.WORKER_KEY:
        raise HTTPException(503, "not configured")
    if not hmac.compare_digest(x_worker_key.encode(), settings.WORKER_KEY.encode()):
        raise HTTPException(401, "unauthorized")


def _fallback(applicant: str) -> str:
    return f"¿Conoces a {applicant}? Si es así, dime qué relación tienen: familiar, amistad, trabajo, vecindad u otra."


async def whatsapp_reference(req: WhatsAppReferenceRequest) -> WhatsAppReferenceResponse:
    if rules.asks_to_stop(req.message):
        return WhatsAppReferenceResponse(answer=rules.OPTED_OUT)
    if rules.refuses(req.message):
        return WhatsAppReferenceResponse(answer=rules.REFUSED)
    # Two messages sent together arrive as two requests: one at a time per person, in order.
    async with _turn(f"reference-{req.companyId}-{req.referenceId}") as user_id:
        return await _answer(req, user_id)


@asynccontextmanager
async def _turn(user_id: str):
    lock, waiting = _turns.get(user_id) or (asyncio.Lock(), 0)
    _turns[user_id] = (lock, waiting + 1)
    try:
        async with lock:
            yield user_id
    finally:
        lock, waiting = _turns[user_id]
        if waiting == 1:
            del _turns[user_id]
        else:
            _turns[user_id] = (lock, waiting - 1)


async def _answer(req: WhatsAppReferenceRequest, user_id: str) -> WhatsAppReferenceResponse:
    key = {"app_name": APP_NAME, "user_id": user_id, "session_id": user_id}
    session = await _session_service.get_session(**key)
    if session is not None and time.time() - session.last_update_time > _IDLE_SECONDS:
        await _drop_session(**key)
        session = None
    before = session.state if session else {}
    knew = rules.still_knows(bool(before.get("reference_knew")), before.get("reference_message"))
    # A plain denial only: with a question, or after saying they know them, the agent reads it. A bare "no" depends on
    # what was asked ("¿la conoces?" or "¿puedes responder?"), so the agent reads that one too.
    if rules.does_not_know(req.message) and not knew and "?" not in req.message and len(req.message.split()) > 1:
        await _drop_session(**key)
        return WhatsAppReferenceResponse(answer=rules.DOES_NOT_KNOW)
    await _get_or_create_pos_session(initial_state={}, **key)
    context = {"firstName": req.firstName, "applicantName": req.applicantName}
    message = Content(role="user", parts=[Part(
        text=f"{req.message}\n\nContext: {json.dumps(context, ensure_ascii=False)}")])
    proposal, other, texts = None, False, []
    # This turn's events only, never session.state: it keeps earlier turns' values.
    async for event in _runner.run_async(user_id=user_id, session_id=user_id, new_message=message, state_delta={
            "reference_message": req.message, "reference_knew": knew, "reference_answer": None}):
        delta = event.actions.state_delta if event.actions else {}
        proposal = proposal or delta.get("pending_action")      # the first: the tool refuses a second
        other = other or bool(delta.get("reference_other_topic"))
        if not event.partial and event.content and event.content.role == "model":
            text = "".join(p.text or "" for p in event.content.parts or [] if not getattr(p, "thought", False)).strip()
            if text:
                texts.append(text)
    if proposal:
        # Over. The backend keeps the one answer; if storing it failed, their next message starts clean.
        await _drop_session(**key)
        fields = proposal["fields"]
        return WhatsAppReferenceResponse(answer=fields["answer"], relationship=fields.get("relationship"))
    if other:
        return WhatsAppReferenceResponse(answer="OTHER_TOPIC")
    return WhatsAppReferenceResponse(answer="PENDING", reply="\n\n".join(texts) or _fallback(req.applicantName))
