"""POS 'Soporte' chat topics (endpoints in routes_/pos_support.py). Each turn's reply and proposal
come from THIS turn's events."""
import json

from google.genai.types import Content, Part

from modules.agent_runtime import (
    _get_or_create_pos_session, _pos_accounting_support_runner, _pos_clients_support_runner,
    _pos_expenses_support_runner, _pos_income_support_runner, _pos_rewards_support_runner,
)
from schemas.common import PendingAction
from schemas.pos_support import (
    PosAccountingSupportRequest, PosAccountingSupportResponse, PosClientsSupportRequest,
    PosClientsSupportResponse, PosExpensesSupportRequest, PosExpensesSupportResponse, PosIncomeSupportRequest,
    PosIncomeSupportResponse, PosRewardsSupportRequest, PosRewardsSupportResponse,
)


async def _run_support_turn(runner, user_id: str, session_id: str, message: Content) -> tuple[str, dict | None]:
    """Runs one turn and returns (reply, pending_action) from its own events.

    The session persists per conversation, so its state still holds the previous turn's
    reply (output_key) and proposal (pending_action). Read from state, an empty model turn
    re-sent the old reply, and a proposal came back on every later turn until another one
    replaced it (2026-11-30) — the same bug /support/whatsapp-reservations fixed.

    The reply is the final response's text, exactly what output_key would have saved
    ("" when the turn is empty). The proposal is what propose_action wrote during this
    turn (its event's state_delta), or None."""
    reply, pending = "", None
    async for event in runner.run_async(user_id=user_id, session_id=session_id, new_message=message):
        delta = event.actions.state_delta if event.actions else {}
        if "pending_action" in delta:
            pending = delta["pending_action"]
        if event.is_final_response() and event.content and event.content.parts:
            text = "".join(p.text or "" for p in event.content.parts if not getattr(p, "thought", False)).strip()
            if text:
                reply = text
    return reply, pending


async def support_pos_clients(req: PosClientsSupportRequest) -> PosClientsSupportResponse:
    user_id = f"pos-clients-support-{req.conversationId}"
    session = await _get_or_create_pos_session(
        app_name="loan_agents_pos_clients_support",
        user_id=user_id,
        session_id=user_id,
        initial_state={"pos_clients_support_reply": ""},
    )

    context = {
        "conversationId": req.conversationId,
        "companyId": req.companyId,
        "clientId": req.clientId,
    }
    message = Content(
        role="user",
        parts=[Part(text=f"{req.message}\n\nContext: {json.dumps(context)}")],
    )
    reply, pending_raw = await _run_support_turn(_pos_clients_support_runner, user_id, session.id, message)
    if not reply:
        reply = "No pude generar una respuesta en este momento. Intenta de nuevo."

    pending_action = PendingAction(**pending_raw) if isinstance(pending_raw, dict) else None

    return PosClientsSupportResponse(reply=reply, pendingAction=pending_action)


async def support_pos_income(req: PosIncomeSupportRequest) -> PosIncomeSupportResponse:
    user_id = f"pos-income-support-{req.conversationId}"
    session = await _get_or_create_pos_session(
        app_name="loan_agents_pos_income_support",
        user_id=user_id,
        session_id=user_id,
        initial_state={"pos_income_support_reply": ""},
    )
    context = {"conversationId": req.conversationId, "companyId": req.companyId}
    message = Content(role="user", parts=[Part(text=f"{req.message}\n\nContext: {json.dumps(context)}")])
    reply, pending_raw = await _run_support_turn(_pos_income_support_runner, user_id, session.id, message)
    if not reply:
        reply = "No pude generar una respuesta en este momento. Intenta de nuevo."

    pending_action = PendingAction(**pending_raw) if isinstance(pending_raw, dict) else None

    return PosIncomeSupportResponse(reply=reply, pendingAction=pending_action)


async def support_pos_expenses(req: PosExpensesSupportRequest) -> PosExpensesSupportResponse:
    user_id = f"pos-expenses-support-{req.conversationId}"
    session = await _get_or_create_pos_session(
        app_name="loan_agents_pos_expenses_support",
        user_id=user_id,
        session_id=user_id,
        initial_state={"pos_expenses_support_reply": ""},
    )
    context = {"conversationId": req.conversationId, "companyId": req.companyId}
    message = Content(role="user", parts=[Part(text=f"{req.message}\n\nContext: {json.dumps(context)}")])
    reply, pending_raw = await _run_support_turn(_pos_expenses_support_runner, user_id, session.id, message)
    if not reply:
        reply = "No pude generar una respuesta en este momento. Intenta de nuevo."

    pending_action = PendingAction(**pending_raw) if isinstance(pending_raw, dict) else None

    return PosExpensesSupportResponse(reply=reply, pendingAction=pending_action)


async def support_pos_accounting(req: PosAccountingSupportRequest) -> PosAccountingSupportResponse:
    user_id = f"pos-accounting-support-{req.conversationId}"
    session = await _get_or_create_pos_session(
        app_name="loan_agents_pos_accounting_support",
        user_id=user_id,
        session_id=user_id,
        initial_state={"pos_accounting_support_reply": ""},
    )
    context = {"conversationId": req.conversationId, "companyId": req.companyId}
    message = Content(role="user", parts=[Part(text=f"{req.message}\n\nContext: {json.dumps(context)}")])
    reply, _ = await _run_support_turn(_pos_accounting_support_runner, user_id, session.id, message)
    if not reply:
        reply = "No pude generar una respuesta en este momento. Intenta de nuevo."
    return PosAccountingSupportResponse(reply=reply)


async def support_pos_rewards(req: PosRewardsSupportRequest) -> PosRewardsSupportResponse:
    user_id = f"pos-rewards-support-{req.conversationId}"
    session = await _get_or_create_pos_session(
        app_name="loan_agents_pos_rewards_support",
        user_id=user_id,
        session_id=user_id,
        initial_state={"pos_rewards_support_reply": ""},
    )
    context = {"conversationId": req.conversationId, "companyId": req.companyId, "clientId": req.clientId}
    message = Content(role="user", parts=[Part(text=f"{req.message}\n\nContext: {json.dumps(context)}")])
    reply, _ = await _run_support_turn(_pos_rewards_support_runner, user_id, session.id, message)
    if not reply:
        reply = "No pude generar una respuesta en este momento. Intenta de nuevo."
    return PosRewardsSupportResponse(reply=reply)
