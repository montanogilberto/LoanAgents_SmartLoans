"""POS operations: advisory one-shot reviews (cash register, expenses, client follow-up, order triage).
None of them writes anything."""
import json
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter
from google.genai.types import Content, Part

from modules.agent_runtime import (
    _one_turn_session, _session_service, _strip_json_fences, _cash_register_runner, _client_followup_runner, _expense_runner,
    _order_triage_runner,
)
from schemas.pos_operations import (
    CashRegisterReviewRequest, CashRegisterReviewResponse, ClientFollowUpSuggestionRequest,
    ClientFollowUpSuggestionResponse, ExpenseCategorizeRequest, ExpenseCategorizeResponse, OrderStaleEntry,
    OrderTriageResponse,
)

router = APIRouter()


@router.post("/cash-register/review-closeout", response_model=CashRegisterReviewResponse)
async def review_cash_register_closeout(req: CashRegisterReviewRequest) -> CashRegisterReviewResponse:
    """Advisory review of a company's cash register daily summary — flags
    whether expected vs. physical cash balances. Never opens, closes, or
    adjusts the register itself; that stays a human action in the app."""
    user_id = f"cashregister-{req.companyId}-{uuid.uuid4()}"
    async with _one_turn_session(
        app_name="loan_agents_cash_register",
        user_id=user_id,
        session_id=str(uuid.uuid4()),
        state={"cash_register_review": "{}"},
    ) as session:

        message = Content(role="user", parts=[Part(text=json.dumps({"companyId": req.companyId}))])
        async for event in _cash_register_runner.run_async(user_id=user_id, session_id=session.id, new_message=message):
            if event.is_final_response() and event.content:
                pass  # final text is read from session state via output_key below

        updated = await _session_service.get_session(app_name="loan_agents_cash_register", user_id=user_id, session_id=session.id)
    raw = updated.state.get("cash_register_review", "{}")
    try:
        result = json.loads(_strip_json_fences(raw)) if isinstance(raw, str) else raw
    except json.JSONDecodeError:
        result = {}

    return CashRegisterReviewResponse(
        status=result.get("status", "unavailable"),
        differenceAmount=float(result.get("differenceAmount", 0.0) or 0.0),
        severity=result.get("severity", "none"),
        explanation=result.get("explanation", ""),
        suggestedActions=result.get("suggestedActions", []),
    )


@router.post("/expenses/categorize", response_model=ExpenseCategorizeResponse)
async def categorize_expense(req: ExpenseCategorizeRequest) -> ExpenseCategorizeResponse:
    """Suggests a category for a new expense and flags likely duplicates or
    unusually high amounts against recent history. Advisory only — never
    creates or edits the expense itself."""
    user_id = f"expense-{req.companyId}-{uuid.uuid4()}"
    async with _one_turn_session(
        app_name="loan_agents_expense",
        user_id=user_id,
        session_id=str(uuid.uuid4()),
        state={"expense_categorization": "{}"},
    ) as session:

        context = {
            "companyId": req.companyId,
            "description": req.description,
            "total": req.total,
            "paymentMethod": req.paymentMethod,
        }
        message = Content(role="user", parts=[Part(text=json.dumps(context))])
        async for event in _expense_runner.run_async(user_id=user_id, session_id=session.id, new_message=message):
            if event.is_final_response() and event.content:
                pass  # final text is read from session state via output_key below

        updated = await _session_service.get_session(app_name="loan_agents_expense", user_id=user_id, session_id=session.id)
    raw = updated.state.get("expense_categorization", "{}")
    try:
        result = json.loads(_strip_json_fences(raw)) if isinstance(raw, str) else raw
    except json.JSONDecodeError:
        result = {}

    return ExpenseCategorizeResponse(
        suggestedCategory=result.get("suggestedCategory", "Otro"),
        isAnomaly=bool(result.get("isAnomaly", False)),
        anomalyReason=result.get("anomalyReason"),
        confidence=float(result.get("confidence", 0.0) or 0.0),
    )


@router.post("/clients/follow-up-suggestion", response_model=ClientFollowUpSuggestionResponse)
async def client_follow_up_suggestion(req: ClientFollowUpSuggestionRequest) -> ClientFollowUpSuggestionResponse:
    """Suggests the next follow-up action and a risk status for one client,
    based on their follow-up history and loan status. Advisory only — never
    contacts the client or writes a follow-up record itself."""
    user_id = f"followup-{req.clientId}-{uuid.uuid4()}"
    async with _one_turn_session(
        app_name="loan_agents_client_followup",
        user_id=user_id,
        session_id=str(uuid.uuid4()),
        state={"client_followup_suggestion": "{}"},
    ) as session:

        context = {"clientId": req.clientId, "companyId": req.companyId}
        message = Content(role="user", parts=[Part(text=json.dumps(context))])
        async for event in _client_followup_runner.run_async(user_id=user_id, session_id=session.id, new_message=message):
            if event.is_final_response() and event.content:
                pass  # final text is read from session state via output_key below

        updated = await _session_service.get_session(app_name="loan_agents_client_followup", user_id=user_id, session_id=session.id)
    raw = updated.state.get("client_followup_suggestion", "{}")
    try:
        result = json.loads(_strip_json_fences(raw)) if isinstance(raw, str) else raw
    except json.JSONDecodeError:
        result = {}

    return ClientFollowUpSuggestionResponse(
        suggestedAction=result.get("suggestedAction", ""),
        riskStatus=result.get("riskStatus", "on_track"),
        reasoning=result.get("reasoning", ""),
    )


@router.post("/orders/triage-summary", response_model=OrderTriageResponse)
async def orders_triage_summary() -> OrderTriageResponse:
    """Read-only summary of today's orders, flagging any stuck too long in a
    non-terminal status. Never changes an order's status itself."""
    user_id = f"ordertriage-{uuid.uuid4()}"
    async with _one_turn_session(
        app_name="loan_agents_order_triage",
        user_id=user_id,
        session_id=str(uuid.uuid4()),
        state={"order_triage_result": "{}"},
    ) as session:

        context = {"nowIso": datetime.now(timezone.utc).isoformat()}
        message = Content(role="user", parts=[Part(text=json.dumps(context))])
        async for event in _order_triage_runner.run_async(user_id=user_id, session_id=session.id, new_message=message):
            if event.is_final_response() and event.content:
                pass  # final text is read from session state via output_key below

        updated = await _session_service.get_session(app_name="loan_agents_order_triage", user_id=user_id, session_id=session.id)
    raw = updated.state.get("order_triage_result", "{}")
    try:
        result = json.loads(_strip_json_fences(raw)) if isinstance(raw, str) else raw
    except json.JSONDecodeError:
        result = {}

    stale = [
        OrderStaleEntry(orderId=int(s.get("orderId", 0)), status=s.get("status", ""), ageMinutes=int(s.get("ageMinutes", 0)))
        for s in result.get("staleOrders", []) if isinstance(s, dict)
    ]
    return OrderTriageResponse(summary=result.get("summary", ""), staleOrders=stale)
