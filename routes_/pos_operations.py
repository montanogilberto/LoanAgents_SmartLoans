"""POS operations: advisory one-shot reviews (cash register, expenses, client follow-up, order triage).
None of them writes anything."""
from fastapi import APIRouter

from modules import pos_operations
from schemas.pos_operations import (
    CashRegisterReviewRequest, CashRegisterReviewResponse, ClientFollowUpSuggestionRequest,
    ClientFollowUpSuggestionResponse, ExpenseCategorizeRequest, ExpenseCategorizeResponse,
    OrderTriageResponse,
)

router = APIRouter()


@router.post("/cash-register/review-closeout", response_model=CashRegisterReviewResponse)
async def review_cash_register_closeout(req: CashRegisterReviewRequest) -> CashRegisterReviewResponse:
    """Advisory review of a company's cash register daily summary — flags
    whether expected vs. physical cash balances. Never opens, closes, or
    adjusts the register itself; that stays a human action in the app."""
    return await pos_operations.review_cash_register_closeout(req)


@router.post("/expenses/categorize", response_model=ExpenseCategorizeResponse)
async def categorize_expense(req: ExpenseCategorizeRequest) -> ExpenseCategorizeResponse:
    """Suggests a category for a new expense and flags likely duplicates or
    unusually high amounts against recent history. Advisory only — never
    creates or edits the expense itself."""
    return await pos_operations.categorize_expense(req)


@router.post("/clients/follow-up-suggestion", response_model=ClientFollowUpSuggestionResponse)
async def client_follow_up_suggestion(req: ClientFollowUpSuggestionRequest) -> ClientFollowUpSuggestionResponse:
    """Suggests the next follow-up action and a risk status for one client,
    based on their follow-up history and loan status. Advisory only — never
    contacts the client or writes a follow-up record itself."""
    return await pos_operations.client_follow_up_suggestion(req)


@router.post("/orders/triage-summary", response_model=OrderTriageResponse)
async def orders_triage_summary() -> OrderTriageResponse:
    """Read-only summary of today's orders, flagging any stuck too long in a
    non-terminal status. Never changes an order's status itself."""
    return await pos_operations.orders_triage_summary()
