"""POS operations: advisory one-shot reviews (cash register, expenses, client follow-up, order triage).
None of them writes anything."""
import json
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter
from google.genai.types import Content, Part

from modules.agent_runtime import (
    _json_output, _run_agent_once, _cash_register_runner, _client_followup_runner, _expense_runner,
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
    message = Content(role="user", parts=[Part(text=json.dumps({"companyId": req.companyId}))])
    state = await _run_agent_once(_cash_register_runner, app_name="loan_agents_cash_register", user_id=user_id, message=message,
                                  state={"cash_register_review": "{}"})
    raw, result = _json_output(state, "cash_register_review")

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
    context = {
        "companyId": req.companyId,
        "description": req.description,
        "total": req.total,
        "paymentMethod": req.paymentMethod,
    }
    message = Content(role="user", parts=[Part(text=json.dumps(context))])
    state = await _run_agent_once(_expense_runner, app_name="loan_agents_expense", user_id=user_id, message=message,
                                  state={"expense_categorization": "{}"})
    raw, result = _json_output(state, "expense_categorization")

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
    context = {"clientId": req.clientId, "companyId": req.companyId}
    message = Content(role="user", parts=[Part(text=json.dumps(context))])
    state = await _run_agent_once(_client_followup_runner, app_name="loan_agents_client_followup", user_id=user_id, message=message,
                                  state={"client_followup_suggestion": "{}"})
    raw, result = _json_output(state, "client_followup_suggestion")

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
    context = {"nowIso": datetime.now(timezone.utc).isoformat()}
    message = Content(role="user", parts=[Part(text=json.dumps(context))])
    state = await _run_agent_once(_order_triage_runner, app_name="loan_agents_order_triage", user_id=user_id, message=message,
                                  state={"order_triage_result": "{}"})
    raw, result = _json_output(state, "order_triage_result")

    stale = [
        OrderStaleEntry(orderId=int(s.get("orderId", 0)), status=s.get("status", ""), ageMinutes=int(s.get("ageMinutes", 0)))
        for s in result.get("staleOrders", []) if isinstance(s, dict)
    ]
    return OrderTriageResponse(summary=result.get("summary", ""), staleOrders=stale)
