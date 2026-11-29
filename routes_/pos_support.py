"""POS 'Soporte' chat: clients, income, expenses, accounting and rewards topics.
Multi-turn (session keyed by conversationId). Agents only PROPOSE writes; the backend executes
them after the person confirms."""
import json

from fastapi import APIRouter
from google.genai.types import Content, Part

from modules.agent_runtime import (
    _session_service, _get_or_create_pos_session, _pos_accounting_support_runner, _pos_clients_support_runner,
    _pos_expenses_support_runner, _pos_income_support_runner, _pos_rewards_support_runner,
)
from schemas.common import PendingAction
from schemas.pos_support import (
    PosAccountingSupportRequest, PosAccountingSupportResponse, PosClientsSupportRequest, PosClientsSupportResponse,
    PosExpensesSupportRequest, PosExpensesSupportResponse, PosIncomeSupportRequest, PosIncomeSupportResponse,
    PosRewardsSupportRequest, PosRewardsSupportResponse,
)

router = APIRouter()


@router.post("/support/pos-clients", response_model=PosClientsSupportResponse)
async def support_pos_clients(req: PosClientsSupportRequest) -> PosClientsSupportResponse:
    """POS 'Soporte' chat, Clientes topic: helps a cashier/admin through the
    new-client registration wizard, and can PROPOSE creating a client when
    the message already gives every required field (see
    agents/pos_clients_support/prompt.py). Never executes the write itself —
    that's the backend's job, only after explicit confirmation."""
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
    async for event in _pos_clients_support_runner.run_async(user_id=user_id, session_id=session.id, new_message=message):
        if event.is_final_response() and event.content:
            pass  # final text is read from session state via output_key below

    updated = await _session_service.get_session(app_name="loan_agents_pos_clients_support", user_id=user_id, session_id=session.id)
    reply = updated.state.get("pos_clients_support_reply", "").strip()
    if not reply:
        reply = "No pude generar una respuesta en este momento. Intenta de nuevo."

    # propose_action (tools/pending_actions.py) writes here during THIS same
    # invocation, before this in-memory session is ever discarded — no
    # cross-request session persistence needed for this to work.
    pending_raw = updated.state.get("pending_action")
    pending_action = PendingAction(**pending_raw) if isinstance(pending_raw, dict) else None

    return PosClientsSupportResponse(reply=reply, pendingAction=pending_action)


@router.post("/support/pos-income", response_model=PosIncomeSupportResponse)
async def support_pos_income(req: PosIncomeSupportRequest) -> PosIncomeSupportResponse:
    """POS 'Soporte' chat, Income topic: explains recorded income using real
    data. Advisory only — never creates or edits an income record itself."""
    user_id = f"pos-income-support-{req.conversationId}"
    session = await _get_or_create_pos_session(
        app_name="loan_agents_pos_income_support",
        user_id=user_id,
        session_id=user_id,
        initial_state={"pos_income_support_reply": ""},
    )
    context = {"conversationId": req.conversationId, "companyId": req.companyId}
    message = Content(role="user", parts=[Part(text=f"{req.message}\n\nContext: {json.dumps(context)}")])
    async for event in _pos_income_support_runner.run_async(user_id=user_id, session_id=session.id, new_message=message):
        if event.is_final_response() and event.content:
            pass

    updated = await _session_service.get_session(app_name="loan_agents_pos_income_support", user_id=user_id, session_id=session.id)
    reply = updated.state.get("pos_income_support_reply", "").strip()
    if not reply:
        reply = "No pude generar una respuesta en este momento. Intenta de nuevo."

    pending_raw = updated.state.get("pending_action")
    pending_action = PendingAction(**pending_raw) if isinstance(pending_raw, dict) else None

    return PosIncomeSupportResponse(reply=reply, pendingAction=pending_action)


@router.post("/support/pos-expenses", response_model=PosExpensesSupportResponse)
async def support_pos_expenses(req: PosExpensesSupportRequest) -> PosExpensesSupportResponse:
    """POS 'Soporte' chat, Expenses topic: explains recorded expenses using
    real data. Advisory only — never creates or edits an expense record itself."""
    user_id = f"pos-expenses-support-{req.conversationId}"
    session = await _get_or_create_pos_session(
        app_name="loan_agents_pos_expenses_support",
        user_id=user_id,
        session_id=user_id,
        initial_state={"pos_expenses_support_reply": ""},
    )
    context = {"conversationId": req.conversationId, "companyId": req.companyId}
    message = Content(role="user", parts=[Part(text=f"{req.message}\n\nContext: {json.dumps(context)}")])
    async for event in _pos_expenses_support_runner.run_async(user_id=user_id, session_id=session.id, new_message=message):
        if event.is_final_response() and event.content:
            pass

    updated = await _session_service.get_session(app_name="loan_agents_pos_expenses_support", user_id=user_id, session_id=session.id)
    reply = updated.state.get("pos_expenses_support_reply", "").strip()
    if not reply:
        reply = "No pude generar una respuesta en este momento. Intenta de nuevo."

    pending_raw = updated.state.get("pending_action")
    pending_action = PendingAction(**pending_raw) if isinstance(pending_raw, dict) else None

    return PosExpensesSupportResponse(reply=reply, pendingAction=pending_action)


@router.post("/support/pos-accounting", response_model=PosAccountingSupportResponse)
async def support_pos_accounting(req: PosAccountingSupportRequest) -> PosAccountingSupportResponse:
    """POS 'Soporte' chat, Accounting topic: explains the real trial balance.
    Advisory only — never posts, edits, or voids a journal entry itself."""
    user_id = f"pos-accounting-support-{req.conversationId}"
    session = await _get_or_create_pos_session(
        app_name="loan_agents_pos_accounting_support",
        user_id=user_id,
        session_id=user_id,
        initial_state={"pos_accounting_support_reply": ""},
    )
    context = {"conversationId": req.conversationId, "companyId": req.companyId}
    message = Content(role="user", parts=[Part(text=f"{req.message}\n\nContext: {json.dumps(context)}")])
    async for event in _pos_accounting_support_runner.run_async(user_id=user_id, session_id=session.id, new_message=message):
        if event.is_final_response() and event.content:
            pass

    updated = await _session_service.get_session(app_name="loan_agents_pos_accounting_support", user_id=user_id, session_id=session.id)
    reply = updated.state.get("pos_accounting_support_reply", "").strip()
    if not reply:
        reply = "No pude generar una respuesta en este momento. Intenta de nuevo."
    return PosAccountingSupportResponse(reply=reply)


@router.post("/support/pos-rewards", response_model=PosRewardsSupportResponse)
async def support_pos_rewards(req: PosRewardsSupportRequest) -> PosRewardsSupportResponse:
    """POS 'Soporte' chat, Rewards topic: a CLIENT (not staff) asking about
    their own loyalty points balance/history. Advisory only, and the agent
    is instructed to never look up any clientId other than req.clientId."""
    user_id = f"pos-rewards-support-{req.conversationId}"
    session = await _get_or_create_pos_session(
        app_name="loan_agents_pos_rewards_support",
        user_id=user_id,
        session_id=user_id,
        initial_state={"pos_rewards_support_reply": ""},
    )
    context = {"conversationId": req.conversationId, "companyId": req.companyId, "clientId": req.clientId}
    message = Content(role="user", parts=[Part(text=f"{req.message}\n\nContext: {json.dumps(context)}")])
    async for event in _pos_rewards_support_runner.run_async(user_id=user_id, session_id=session.id, new_message=message):
        if event.is_final_response() and event.content:
            pass

    updated = await _session_service.get_session(app_name="loan_agents_pos_rewards_support", user_id=user_id, session_id=session.id)
    reply = updated.state.get("pos_rewards_support_reply", "").strip()
    if not reply:
        reply = "No pude generar una respuesta en este momento. Intenta de nuevo."
    return PosRewardsSupportResponse(reply=reply)
