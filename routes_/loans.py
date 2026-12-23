"""Loans: chat negotiation/support, proposal analysis, contract.
/negotiate and /contract are server-to-server (X-Worker-Key)."""
from fastapi import APIRouter, Depends

from modules import loans, worker_auth
from schemas.loans import (
    AnalyzeProposalRequest, AnalyzeProposalResponse, ContractRequest, ContractResponse, NegotiateRequest,
    NegotiateResponse,
)

router = APIRouter()


@router.post("/negotiate", response_model=NegotiateResponse, dependencies=[Depends(worker_auth.authorized)])
async def negotiate(req: NegotiateRequest) -> NegotiateResponse:
    """Two paths share this endpoint (the backend always calls /negotiate):

    - SUPPORT (a `topic` is present, or the speaker is a lender): runs the
      single Support Agent — cuenta / contratos / legal (GUÍA). Lenders never
      negotiate against the assistant, so they always get support.
    - NEGOTIATION (borrower, no topic): the full pipeline Risk ->
      Recommendation -> Borrower -> Lender -> Negotiation; only the final
      synthesis is returned.
    """
    return await loans.negotiate(req)


@router.post("/analyze-proposal", response_model=AnalyzeProposalResponse)
async def analyze_proposal(req: AnalyzeProposalRequest) -> AnalyzeProposalResponse:
    """Smart Score + suggested terms for ONE specific proposal, called by the
    frontend before a lender accepts. Distinct from /negotiate, whose full
    pipeline only ever returns a chat reply and discards the Risk/
    Recommendation structured output — this runs just Risk -> Recommendation
    (no Borrower/Lender/Negotiation synthesis) and returns it directly. The
    raw score breakdown and loan history are fetched straight from the
    backend, not through the LLM, since they're just data display.
    """
    return await loans.analyze_proposal(req)


@router.post("/contract", response_model=ContractResponse, dependencies=[Depends(worker_auth.authorized)])
async def contract(req: ContractRequest) -> ContractResponse:
    """Runs the Contract Agent once a conversation has reached 'accepted'
    status — a one-time terminal action, not something that runs per message."""
    return await loans.contract(req)
