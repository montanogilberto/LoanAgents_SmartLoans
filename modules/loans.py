"""Loans: chat negotiation/support, proposal analysis and contract (endpoints in routes_/loans.py),
plus the rules decided in code, not by the model (traffic light)."""
import asyncio
import json
import uuid

from google.genai.types import Content, Part

from modules import help_videos
from modules.agent_runtime import (
    _analysis_runner, _contract_runner, _json_output, _negotiate_runner, _run_agent_once, _support_runner,
)
from schemas.loans import (
    AnalyzeProposalRequest, AnalyzeProposalResponse, ContractRequest, ContractResponse, NegotiateRequest,
    NegotiateResponse, Recommendation, RiskAssessment,
)
from tools.backend_api import get_available_credit, get_client_loans, get_credit_score


NEAR_LIMIT_SHARE = 0.8   # same cutoff as the app's traffic light (smartloans requestCoverage.ts)


def _traffic_light(credit_score: dict, available: dict, amount: float, requested_rate: float,
                   risk: dict, rec: dict) -> tuple[dict, dict]:
    """Code, not prompt (user 2026-11-29): the verdict follows the app's traffic light.
    - High only with bad history in the app (late payments or defaults). Then the LLM's own terms stand.
    - Otherwise Low when the amount fits within 80 % of the available credit, else Medium. Never High,
      and never a rate above the one the borrower asked for: no history is not bad history.
    A score that can't be read leaves the LLM's output untouched."""
    if not (isinstance(credit_score, dict) and credit_score.get("score")):
        return risk, rec
    risk, rec = dict(risk), dict(rec)
    inputs = credit_score.get("inputs") or {}
    defaults, late = int(inputs.get("defaults") or 0), int(inputs.get("latePayments") or 0)
    if credit_score.get("isNewBorrower"):
        risk["label"] = credit_score.get("label") or "Nuevo"
    if defaults > 0 or late > 0:
        risk["riskTier"] = "High"
        return risk, rec
    line = available.get("availableCredit") if isinstance(available, dict) else None
    eligible = bool(((available or {}).get("breakdown") or {}).get("kycEligible", True))
    fits = isinstance(line, (int, float)) and eligible and amount <= float(line) * NEAR_LIMIT_SHARE
    tier = "Low" if fits else "Medium"
    if risk.get("riskTier") != tier:
        risk["riskTier"] = tier
        risk["reasoning"] = (
            f"Sin pagos tardíos ni incumplimientos; el monto cabe en su crédito disponible (${float(line):,.0f})."
            if fits else
            "Sin pagos tardíos ni incumplimientos, pero el monto usa casi todo su crédito disponible o no se pudo leer: "
            "valida el riesgo antes de aprobar.")
    raised = False
    for d, key in ((risk, "recommendedRate"), (rec, "suggestedRate")):
        try:
            if d.get(key) is None or float(d[key]) > requested_rate:
                raised = raised or (key == "suggestedRate" and d.get(key) is not None)
                d[key] = requested_rate
        except (TypeError, ValueError):
            d[key] = requested_rate
    if raised:
        rec["rationale"] = "Se respeta la tasa que pidió: no tiene historial negativo en la plataforma."
    return risk, rec


async def negotiate(req: NegotiateRequest) -> NegotiateResponse:
    """The reply, plus the help video that goes with it when one fits."""
    video = asyncio.create_task(help_videos.recommend(req.companyId, req.speakerRole, req.message))
    try:
        reply = await _reply(req)
        return NegotiateResponse(reply=reply, videoId=await video)
    finally:
        video.cancel()  # no-op once done; a failed reply doesn't leave it running


async def _reply(req: NegotiateRequest) -> str:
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
        state = await _run_agent_once(_support_runner, app_name="loan_agents_support", user_id=user_id,
                                      message=message, state={"support_reply": ""})
        reply = state.get("support_reply", "").strip()
        if not reply:
            reply = "No pude generar una respuesta en este momento. Intenta de nuevo."
        return reply

    state = await _run_agent_once(
        _negotiate_runner, app_name="loan_agents", user_id=user_id, message=message,
        # Seeded so a downstream agent never KeyErrors reading a step an
        # earlier agent failed to write.
        state={
            "risk_assessment": "{}",
            "recommendation": "{}",
            "borrower_position": "{}",
            "lender_position": "{}",
            "negotiation_reply": "",
        },
    )
    reply = state.get("negotiation_reply", "").strip()
    if not reply:
        reply = "No pude generar una respuesta en este momento. Intenta de nuevo."
    return reply


async def analyze_proposal(req: AnalyzeProposalRequest) -> AnalyzeProposalResponse:
    credit_score = get_credit_score(req.borrowerId, req.companyId)
    available = get_available_credit(req.borrowerId, req.companyId)
    loan_history = get_client_loans(req.borrowerId, req.companyId)

    user_id = f"analysis-{req.borrowerId}-{uuid.uuid4()}"
    context = {
        "borrowerId": req.borrowerId,
        "companyId": req.companyId,
        "requestedAmount": req.requestedAmount,
        "requestedRate": req.requestedRate,
        "requestedTermMonths": req.requestedTermMonths,
    }
    message = Content(role="user", parts=[Part(text=json.dumps(context))])
    state = await _run_agent_once(_analysis_runner, app_name="loan_agents_analysis", user_id=user_id, message=message,
                                  state={"risk_assessment": "{}", "recommendation": "{}"})

    _, risk = _json_output(state, "risk_assessment")
    _, rec = _json_output(state, "recommendation")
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


async def contract(req: ContractRequest) -> ContractResponse:
    user_id = f"contract-{req.conversationId}"
    context = {
        "conversationId": req.conversationId,
        "loanId": req.loanId,
        "companyId": req.companyId,
        "borrowerClientId": req.borrowerClientId,
        "lenderClientId": req.lenderClientId,
    }
    message = Content(role="user", parts=[Part(text=json.dumps(context))])
    state = await _run_agent_once(_contract_runner, app_name="loan_agents_contract", user_id=user_id, message=message,
                                  state={"contract_result": "{}"})
    _, result = _json_output(state, "contract_result")

    return ContractResponse(
        status=result.get("status", "error"),
        contractId=result.get("contractId"),
        message=result.get("message", "No se pudo procesar el contrato."),
    )
