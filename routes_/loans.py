"""Loans: chat negotiation/support, proposal analysis, contract."""
import json
import uuid

from fastapi import APIRouter
from google.genai.types import Content, Part

from modules.agent_runtime import (
    _one_turn_session, _session_service, _strip_json_fences, _analysis_runner, _contract_runner, _negotiate_runner, _support_runner,
)
from schemas.loans import (
    AnalyzeProposalRequest, AnalyzeProposalResponse, ContractRequest, ContractResponse, NegotiateRequest,
    NegotiateResponse, Recommendation, RiskAssessment,
)
from modules.loans import _traffic_light
from tools.backend_api import get_available_credit, get_client_loans, get_credit_score

router = APIRouter()


@router.post("/negotiate", response_model=NegotiateResponse)
async def negotiate(req: NegotiateRequest) -> NegotiateResponse:
    """Two paths share this endpoint (the backend always calls /negotiate):

    - SUPPORT (a `topic` is present, or the speaker is a lender): runs the
      single Support Agent — cuenta / contratos / legal (GUÍA). Lenders never
      negotiate against the assistant, so they always get support.
    - NEGOTIATION (borrower, no topic): the full pipeline Risk ->
      Recommendation -> Borrower -> Lender -> Negotiation; only the final
      synthesis is returned.
    """
    user_id = f"conv-{req.conversationId}"
    is_support = bool(req.topic) or req.speakerRole == "lender"

    context = {
        "conversationId": req.conversationId,
        "borrowerId": req.borrowerId,
        "companyId": req.companyId,
        "speakerRole": req.speakerRole,
        "topic": req.topic,
    }
    message = Content(
        role="user",
        parts=[Part(text=f"{req.message}\n\nContext: {json.dumps(context)}")],
    )

    if is_support:
        async with _one_turn_session(
            app_name="loan_agents_support",
            user_id=user_id,
            session_id=str(uuid.uuid4()),
            state={"support_reply": ""},
        ) as session:
            async for event in _support_runner.run_async(user_id=user_id, session_id=session.id, new_message=message):
                if event.is_final_response() and event.content:
                    pass  # final text is read from session state via output_key below
            updated = await _session_service.get_session(app_name="loan_agents_support", user_id=user_id, session_id=session.id)
        reply = updated.state.get("support_reply", "").strip()
        if not reply:
            reply = "No pude generar una respuesta en este momento. Intenta de nuevo."
        return NegotiateResponse(reply=reply)

    async with _one_turn_session(
        app_name="loan_agents",
        user_id=user_id,
        session_id=str(uuid.uuid4()),
        # Seeded so a downstream agent never KeyErrors reading a step an
        # earlier agent failed to write.
        state={
            "risk_assessment": "{}",
            "recommendation": "{}",
            "borrower_position": "{}",
            "lender_position": "{}",
            "negotiation_reply": "",
        },
    ) as session:

        async for event in _negotiate_runner.run_async(user_id=user_id, session_id=session.id, new_message=message):
            if event.is_final_response() and event.content:
                pass  # final text is read from session state via output_key below

        updated = await _session_service.get_session(app_name="loan_agents", user_id=user_id, session_id=session.id)
    reply = updated.state.get("negotiation_reply", "").strip()
    if not reply:
        reply = "No pude generar una respuesta en este momento. Intenta de nuevo."
    return NegotiateResponse(reply=reply)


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
    credit_score = get_credit_score(req.borrowerId, req.companyId)
    available = get_available_credit(req.borrowerId, req.companyId)
    loan_history = get_client_loans(req.borrowerId, req.companyId)

    user_id = f"analysis-{req.borrowerId}-{uuid.uuid4()}"
    async with _one_turn_session(
        app_name="loan_agents_analysis",
        user_id=user_id,
        session_id=str(uuid.uuid4()),
        state={"risk_assessment": "{}", "recommendation": "{}"},
    ) as session:

        context = {
            "borrowerId": req.borrowerId,
            "companyId": req.companyId,
            "requestedAmount": req.requestedAmount,
            "requestedRate": req.requestedRate,
            "requestedTermMonths": req.requestedTermMonths,
        }
        message = Content(role="user", parts=[Part(text=json.dumps(context))])

        async for event in _analysis_runner.run_async(user_id=user_id, session_id=session.id, new_message=message):
            if event.is_final_response() and event.content:
                pass  # final text is read from session state via output_key below

        updated = await _session_service.get_session(app_name="loan_agents_analysis", user_id=user_id, session_id=session.id)

    def _parse(key: str) -> dict:
        raw = updated.state.get(key, "{}")
        try:
            return json.loads(_strip_json_fences(raw)) if isinstance(raw, str) else raw
        except json.JSONDecodeError:
            return {}

    risk = _parse("risk_assessment")
    rec = _parse("recommendation")
    risk, rec = _traffic_light(credit_score, available, float(req.requestedAmount or 0), req.requestedRate, risk, rec)

    return AnalyzeProposalResponse(
        creditScore=credit_score,
        loanHistory=loan_history,
        riskAssessment=RiskAssessment(
            score=risk.get("score"),
            label=risk.get("label", ""),
            riskTier=risk.get("riskTier", "Unknown"),
            recommendedRate=risk.get("recommendedRate"),
            reasoning=risk.get("reasoning", ""),
        ),
        recommendation=Recommendation(
            suggestedAmount=rec.get("suggestedAmount"),
            suggestedRate=rec.get("suggestedRate"),
            suggestedTermMonths=rec.get("suggestedTermMonths"),
            rationale=rec.get("rationale", ""),
        ),
    )


@router.post("/contract", response_model=ContractResponse)
async def contract(req: ContractRequest) -> ContractResponse:
    """Runs the Contract Agent once a conversation has reached 'accepted'
    status — a one-time terminal action, not something that runs per message."""
    user_id = f"contract-{req.conversationId}"
    async with _one_turn_session(
        app_name="loan_agents_contract",
        user_id=user_id,
        session_id=str(uuid.uuid4()),
        state={"contract_result": "{}"},
    ) as session:

        context = {
            "conversationId": req.conversationId,
            "loanId": req.loanId,
            "companyId": req.companyId,
            "borrowerClientId": req.borrowerClientId,
            "lenderClientId": req.lenderClientId,
        }
        message = Content(role="user", parts=[Part(text=json.dumps(context))])

        async for event in _contract_runner.run_async(user_id=user_id, session_id=session.id, new_message=message):
            if event.is_final_response() and event.content:
                pass

        updated = await _session_service.get_session(app_name="loan_agents_contract", user_id=user_id, session_id=session.id)
    raw = updated.state.get("contract_result", "{}")
    try:
        result = json.loads(_strip_json_fences(raw)) if isinstance(raw, str) else raw
    except json.JSONDecodeError:
        result = {}

    return ContractResponse(
        status=result.get("status", "error"),
        contractId=result.get("contractId"),
        message=result.get("message", "No se pudo procesar el contrato."),
    )
