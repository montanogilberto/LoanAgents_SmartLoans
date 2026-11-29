"""
SmartLoans AI Loan Agents — API entry point.

smartloans_backend (modules/loanChat.py) calls POST /negotiate whenever a
borrower or lender sends a message in a conversation with the AI agent
counterpart, and POST /contract once a conversation reaches 'accepted'
status. This service is otherwise fully independent from the backend — it
only talks to it over HTTP (see tools/backend_api.py).

Run:
    uvicorn main:app --host 0.0.0.0 --port 8080
"""
import asyncio
import base64
import json
import logging
import os
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Literal

import httpx
from collections import defaultdict, deque

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from google.adk.runners import Runner  # noqa: F401 — kept for type references
from google.adk.sessions import InMemorySessionService
from google.genai.types import Content, Part

from agents.id_document.ine_ids import clean_ine_ids, clean_vigencia
from agents.id_document.curp import clean_curp
from agents.id_document.clave_elector import clean_clave_elector

from agents import (
    orchestrator_agent, contract_agent, id_document_agent, face_validation_agent,
    analysis_agent, evidence_validation_agent, transfer_extraction_agent, cash_register_agent, expense_agent,
    ticket_extraction_agent, client_followup_agent, order_triage_agent, pos_clients_support_agent,
    pos_income_support_agent, pos_expenses_support_agent, pos_accounting_support_agent,
    pos_rewards_support_agent, whatsapp_reservations_agent, product_extraction_agent,
    product_web_lookup_agent, whatsapp_topic_agent, whatsapp_insights_agent, whatsapp_campaign_agent,
    service_finder_agent, business_menu_agent,
)
from agents.whatsapp_campaign.prompt import runs_campaign
from agents.support import support_agent
from agents.whatsapp_topic.prompt import OUTCOMES as WHATSAPP_OUTCOMES, TOPICS as WHATSAPP_TOPICS
from agents.service_finder.catalog import SERVICES as FINDER_SERVICES, SERVICE_IDS as FINDER_SERVICE_IDS
from agents.business_menu.catalog import POS_MODULES as MENU_POS_MODULES, MODULE_IDS as MENU_MODULE_IDS
from agents.business_menu.extract import MAX_FILE_BYTES as MENU_MAX_FILE_BYTES, MenuFileError, file_to_parts as menu_file_to_parts
from agents.business_intake.website import WebsiteError, fetch_website
from agents.transfer_extraction.reconcile import review_extraction
from agents.ticket_extraction.matching import MATCHED, UNAVAILABLE, match_product, match_supplier, parse_pack
from agents.ticket_extraction.proposal import build_proposal, evaluate
from agents.ticket_extraction.reconcile import normalize_line_items, payment_label, reconcile
from agents.product_extraction.reconcile import reconcile as reconcile_product_label
from agents.product_web_lookup.reconcile import reconcile_web_lookup
from config.settings import PORT
from intake_api import router as intake_router
from site_commercial.routes import router as site_router
from voice.twilio_bridge import router as voice_router
from voice.collections_bridge import router as collections_voice_router
from voice.aval_bridge import router as aval_voice_router
from collections_api import router as collections_router
from proof_documents_api import router as proof_documents_router
from smart_score_api import router as smart_score_router
from metering import MeteredRunner, metering_middleware
from tools.backend_api import get_available_credit, get_credit_score, get_client_loans, list_products, list_suppliers
from tools.operational_notices import context_notices, fetch_active_notices

logger = logging.getLogger(__name__)

# Without a handler only WARNING+ reached the Azure log (Python's last-resort handler), so the
# voice calls' "[aval] call finished {...}" summary never showed (2026-11-28). INFO for our voice
# bridges only: library INFO (httpx URLs, ADK requests) can carry keys or conversation text.
logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("voice").setLevel(logging.INFO)

app = FastAPI(title="LoanAgents SmartLoans")

# Bills each agent run's real token usage to the request's company (see metering.py).
app.middleware("http")(metering_middleware)

# --------------------------------------------------
# CORS configuration
# --------------------------------------------------
# /negotiate and /contract are called server-to-server by smartloans_backend,
# which needs no CORS. /extract-id-fields is different: the Ionic app calls it
# straight from the WebView, whose origin is https://localhost on Android and
# capacitor://localhost on iOS. Without this the browser blocks the preflight
# and the call fails as "TypeError: Failed to fetch" before it ever leaves the
# device. Mirrors the origin list in smartloans_backend/main.py.
origins = [
    # Local development / Capacitor WebView
    "http://localhost",
    "https://localhost",
    "http://localhost:3000",
    "http://localhost:8000",
    "http://localhost:8100",
    "http://localhost:5173",
    "capacitor://localhost",
    "ionic://localhost",

    # Azure Static Web Apps / Production
    "https://wonderful-island-0e351d910.5.azurestaticapps.net",
    "https://delightful-river-039129e0f.5.azurestaticapps.net",
    "https://mango-smoke-0323ed91e.3.azurestaticapps.net",
    "https://proud-grass-09761cb1e.1.azurestaticapps.net",
    "https://ashy-ground-041405f1e.7.azurestaticapps.net",
    # SmartLoans site (signup service finder)
    "https://orange-sand-02bfe2210.7.azurestaticapps.net",

    # Custom domain
    "https://www.rpmtoolsmx.com",

    # GMO Ecosystem website ("Ask the Factory", visits, leads — intake_api.py,
    # site_commercial/) and its local dev server
    "https://www.gmoecosystem.com",
    "https://gmoecosystem.com",
    "https://kind-coast-035f5401e.5.azurestaticapps.net",
    "http://localhost:8080",

    # Backend API (server-to-server)
    "https://smartloansbackend.azurewebsites.net",
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# GMO Ecosystem website: Business Intake chat + visit counter, AI token allowance,
# leads and lead follow-up (see intake_api.py and site_commercial/).
app.include_router(intake_router)
app.include_router(site_router)
# Live phone calls: Twilio Media Streams <-> Gemini Live (voice/twilio_bridge.py).
app.include_router(voice_router)
# Loan collections: each refuses everything until its own secret is set.
app.include_router(collections_voice_router)
app.include_router(collections_router)
# Calls to a proposed aval: off until AVAL_CALL_SECRET is set.
app.include_router(aval_voice_router)
# Comprobante de domicilio / nómina vs INE. Same rule: off until enabled.
app.include_router(proof_documents_router)
# smartScore (payment capacity, shadow mode). Same rule: off until enabled.
app.include_router(smart_score_router)


def _strip_json_fences(text: str) -> str:
    """Gemini occasionally wraps JSON output in ```json ... ``` fences
    despite being told not to — strip them before json.loads()."""
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = stripped.split("\n", 1)[-1]
        if stripped.endswith("```"):
            stripped = stripped[: -3]
    return stripped.strip()

_session_service = InMemorySessionService()


async def _get_or_create_pos_session(app_name: str, user_id: str, session_id: str, initial_state: dict):
    """POS 'Soporte' topics key session_id by conversationId (not a fresh
    uuid4 per call) so ADK's own session history carries a cashier's
    multi-turn message across separate HTTP requests — e.g. "quiero
    registrar un ingreso" -> agent asks for the product -> cashier answers
    -> agent asks for payment method -> etc. Without this, each /support/
    pos-* call started a brand-new session with zero memory of anything
    said before (see tools/pending_actions.py's docstring — this is the
    fix that docstring flagged as separate future work). In-process only,
    same InMemorySessionService durability tradeoff already accepted for
    _PENDING_ACTIONS in the backend: a restart loses an in-progress
    multi-turn gather, and the cashier just starts over."""
    existing = await _session_service.get_session(app_name=app_name, user_id=user_id, session_id=session_id)
    if existing is not None:
        return existing
    return await _session_service.create_session(
        app_name=app_name, user_id=user_id, session_id=session_id, state=initial_state,
    )
_negotiate_runner = MeteredRunner(agent=orchestrator_agent, app_name="loan_agents", session_service=_session_service)
_support_runner = MeteredRunner(agent=support_agent, app_name="loan_agents_support", session_service=_session_service)
_contract_runner = MeteredRunner(agent=contract_agent, app_name="loan_agents_contract", session_service=_session_service)
_id_extraction_runner = MeteredRunner(agent=id_document_agent, app_name="loan_agents_id", session_service=_session_service)
_face_validation_runner = MeteredRunner(agent=face_validation_agent, app_name="loan_agents_face", session_service=_session_service)
_analysis_runner = MeteredRunner(agent=analysis_agent, app_name="loan_agents_analysis", session_service=_session_service)
_transfer_extraction_runner = MeteredRunner(agent=transfer_extraction_agent, app_name="loan_agents_transfer", session_service=_session_service)
_evidence_runner = MeteredRunner(agent=evidence_validation_agent, app_name="loan_agents_evidence", session_service=_session_service)
_cash_register_runner = MeteredRunner(agent=cash_register_agent, app_name="loan_agents_cash_register", session_service=_session_service)
_expense_runner = MeteredRunner(agent=expense_agent, app_name="loan_agents_expense", session_service=_session_service)
_ticket_extraction_runner = MeteredRunner(agent=ticket_extraction_agent, app_name="loan_agents_ticket", session_service=_session_service)
_product_extraction_runner = MeteredRunner(agent=product_extraction_agent, app_name="loan_agents_product", session_service=_session_service)
_product_web_lookup_runner = MeteredRunner(agent=product_web_lookup_agent, app_name="loan_agents_product_web", session_service=_session_service)
_client_followup_runner = MeteredRunner(agent=client_followup_agent, app_name="loan_agents_client_followup", session_service=_session_service)
_order_triage_runner = MeteredRunner(agent=order_triage_agent, app_name="loan_agents_order_triage", session_service=_session_service)
_pos_clients_support_runner = MeteredRunner(agent=pos_clients_support_agent, app_name="loan_agents_pos_clients_support", session_service=_session_service)
_pos_income_support_runner = MeteredRunner(agent=pos_income_support_agent, app_name="loan_agents_pos_income_support", session_service=_session_service)
_pos_expenses_support_runner = MeteredRunner(agent=pos_expenses_support_agent, app_name="loan_agents_pos_expenses_support", session_service=_session_service)
_pos_accounting_support_runner = MeteredRunner(agent=pos_accounting_support_agent, app_name="loan_agents_pos_accounting_support", session_service=_session_service)
_pos_rewards_support_runner = MeteredRunner(agent=pos_rewards_support_agent, app_name="loan_agents_pos_rewards_support", session_service=_session_service)
_whatsapp_reservations_runner = MeteredRunner(agent=whatsapp_reservations_agent, app_name="loan_agents_whatsapp_reservations", session_service=_session_service)
# Same app_name and session as the company agent: the route picks one of the two
# per message and both read the same chat history.
_whatsapp_campaign_runner = MeteredRunner(agent=whatsapp_campaign_agent, app_name="loan_agents_whatsapp_reservations", session_service=_session_service)
_whatsapp_topic_runner = MeteredRunner(agent=whatsapp_topic_agent, app_name="loan_agents_whatsapp_topic", session_service=_session_service)
_business_menu_runner = MeteredRunner(agent=business_menu_agent, app_name="loan_agents_business_menu", session_service=_session_service)
_service_finder_runner = MeteredRunner(agent=service_finder_agent, app_name="loan_agents_service_finder", session_service=_session_service)
_whatsapp_insights_runner = MeteredRunner(agent=whatsapp_insights_agent, app_name="loan_agents_whatsapp_insights", session_service=_session_service)


class NegotiateRequest(BaseModel):
    conversationId: int
    borrowerId: int
    companyId: int
    message: str
    speakerRole: str = "borrower"
    # 'account' | 'contract' | 'legal' — routes to the Support Agent (GUÍA
    # for legal). None = free-form; lenders still get support (they never
    # negotiate against the assistant).
    topic: str | None = None


class NegotiateResponse(BaseModel):
    reply: str


@app.post("/negotiate", response_model=NegotiateResponse)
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
        session = await _session_service.create_session(
            app_name="loan_agents_support",
            user_id=user_id,
            session_id=str(uuid.uuid4()),
            state={"support_reply": ""},
        )
        async for event in _support_runner.run_async(user_id=user_id, session_id=session.id, new_message=message):
            if event.is_final_response() and event.content:
                pass  # final text is read from session state via output_key below
        updated = await _session_service.get_session(app_name="loan_agents_support", user_id=user_id, session_id=session.id)
        reply = updated.state.get("support_reply", "").strip()
        if not reply:
            reply = "No pude generar una respuesta en este momento. Intenta de nuevo."
        return NegotiateResponse(reply=reply)

    session = await _session_service.create_session(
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
    )

    async for event in _negotiate_runner.run_async(user_id=user_id, session_id=session.id, new_message=message):
        if event.is_final_response() and event.content:
            pass  # final text is read from session state via output_key below

    updated = await _session_service.get_session(app_name="loan_agents", user_id=user_id, session_id=session.id)
    reply = updated.state.get("negotiation_reply", "").strip()
    if not reply:
        reply = "No pude generar una respuesta en este momento. Intenta de nuevo."
    return NegotiateResponse(reply=reply)


class AnalyzeProposalRequest(BaseModel):
    borrowerId: int
    companyId: int
    requestedAmount: float
    requestedRate: float
    requestedTermMonths: int


class RiskAssessment(BaseModel):
    score: int | None = None
    label: str = ""
    riskTier: str = "Unknown"
    recommendedRate: float | None = None
    reasoning: str = ""


class Recommendation(BaseModel):
    suggestedAmount: float | None = None
    suggestedRate: float | None = None
    suggestedTermMonths: int | None = None
    rationale: str = ""


class AnalyzeProposalResponse(BaseModel):
    creditScore: dict = {}
    loanHistory: list[dict] = []
    riskAssessment: RiskAssessment
    recommendation: Recommendation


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


@app.post("/analyze-proposal", response_model=AnalyzeProposalResponse)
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
    session = await _session_service.create_session(
        app_name="loan_agents_analysis",
        user_id=user_id,
        session_id=str(uuid.uuid4()),
        state={"risk_assessment": "{}", "recommendation": "{}"},
    )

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


class ContractRequest(BaseModel):
    conversationId: int
    loanId: int
    companyId: int
    borrowerClientId: int
    lenderClientId: int


class ContractResponse(BaseModel):
    status: str
    contractId: int | None = None
    message: str


@app.post("/contract", response_model=ContractResponse)
async def contract(req: ContractRequest) -> ContractResponse:
    """Runs the Contract Agent once a conversation has reached 'accepted'
    status — a one-time terminal action, not something that runs per message."""
    user_id = f"contract-{req.conversationId}"
    session = await _session_service.create_session(
        app_name="loan_agents_contract",
        user_id=user_id,
        session_id=str(uuid.uuid4()),
        state={"contract_result": "{}"},
    )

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


class ExtractIdRequest(BaseModel):
    # URL is preferred — smartloans_backend already uploads every capture to
    # its (public-read) blob container before this would ever run, so
    # fetching server-side avoids round-tripping the same multi-MB image as
    # base64 over the wire twice. base64 stays supported as a fallback for
    # callers that haven't uploaded yet.
    imageFrontUrl: str | None = None
    imageBackUrl: str | None = None
    imageFrontBase64: str | None = None
    imageBackBase64: str | None = None


class ExtractIdFields(BaseModel):
    nombre: str = ""
    domicilio: str = ""
    curp: str = ""
    claveElector: str = ""
    fechaNacimiento: str = ""
    # RFC-015: from the BACK's machine-readable zone. 9 / 13 digits or empty.
    cic: str = ""
    ocr: str = ""
    # RFC-015: last year of the front's "VIGENCIA" (valid through Dec 31), or empty.
    vigencia: str = ""


class ExtractIdResponse(BaseModel):
    fields: ExtractIdFields
    lowConfidenceFields: list[str] = []


def _decode_image(image_base64: str) -> bytes:
    data = image_base64.split(",", 1)[1] if image_base64.startswith("data:") else image_base64
    return base64.b64decode(data)


async def _fetch_image_bytes(url: str) -> bytes:
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        return resp.content


async def _resolve_image(url: str | None, image_base64: str | None) -> bytes | None:
    if url:
        return await _fetch_image_bytes(url)
    if image_base64:
        return _decode_image(image_base64)
    return None


@app.post("/extract-id-fields", response_model=ExtractIdResponse)
async def extract_id_fields(req: ExtractIdRequest) -> ExtractIdResponse:
    """Reads a Mexican INE photo (front, optionally back) and extracts KYC
    fields via Gemini vision. smartloans_backend's Azure Document
    Intelligence path reliably fails on the front's watermark-obscured
    fields (Domicilio, CURP, Clave de Elector) — this is the alternative
    for exactly those fields, and is instructed to return an empty string
    rather than guess whenever a field isn't actually legible."""
    front_bytes = await _resolve_image(req.imageFrontUrl, req.imageFrontBase64)
    if not front_bytes:
        raise HTTPException(status_code=400, detail="imageFrontUrl or imageFrontBase64 is required")
    back_bytes = await _resolve_image(req.imageBackUrl, req.imageBackBase64)

    user_id = f"idextract-{uuid.uuid4()}"
    session = await _session_service.create_session(
        app_name="loan_agents_id",
        user_id=user_id,
        session_id=str(uuid.uuid4()),
        state={"id_extraction_result": "{}"},
    )

    parts = [
        Part(text="FRONT image of the INE is attached below."),
        Part.from_bytes(data=front_bytes, mime_type="image/jpeg"),
    ]
    if back_bytes:
        parts.append(Part(text="BACK image of the INE is attached below."))
        parts.append(Part.from_bytes(data=back_bytes, mime_type="image/jpeg"))

    message = Content(role="user", parts=parts)

    async for event in _id_extraction_runner.run_async(user_id=user_id, session_id=session.id, new_message=message):
        if event.is_final_response() and event.content:
            pass  # final text is read from session state via output_key below

    updated = await _session_service.get_session(app_name="loan_agents_id", user_id=user_id, session_id=session.id)
    raw = updated.state.get("id_extraction_result", "{}")
    try:
        result = json.loads(_strip_json_fences(raw)) if isinstance(raw, str) else raw
    except json.JSONDecodeError:
        result = {}

    # CIC/OCR feed an INE authenticity check: a wrong digit count is blanked
    # (and flagged) instead of passed on — agents/id_document/ine_ids.py.
    cic, ocr, dropped = clean_ine_ids(result.get("cic", ""), result.get("ocr", ""))
    vigencia, vigencia_dropped = clean_vigencia(result.get("vigencia", ""))
    if vigencia_dropped:
        dropped.append("vigencia")
    # CURP: kept only when its check digit confirms the reading — agents/id_document/curp.py.
    curp, curp_flags = clean_curp(result.get("curp", ""), result.get("fechaNacimiento", ""))
    # Clave de elector: 18-character layout, cross-checked with the birth date and
    # the (check-digit-valid) CURP — agents/id_document/clave_elector.py.
    clave_elector, clave_flags = clean_clave_elector(
        result.get("claveElector", ""), result.get("fechaNacimiento", ""), curp,
    )
    fields = ExtractIdFields(
        nombre=result.get("nombre", ""),
        domicilio=result.get("domicilio", ""),
        curp=curp,
        claveElector=clave_elector,
        fechaNacimiento=result.get("fechaNacimiento", ""),
        cic=cic,
        ocr=ocr,
        vigencia=vigencia,
    )
    low_confidence = list(dict.fromkeys([*(result.get("lowConfidenceFields") or []), *dropped, *curp_flags, *clave_flags]))
    return ExtractIdResponse(fields=fields, lowConfidenceFields=low_confidence)


class FaceAsset(BaseModel):
    """One captured asset. URL is preferred for the same reason as
    ExtractIdRequest — smartloans_backend has already uploaded every capture to
    the (public-read) blob container, so fetching server-side avoids
    round-tripping multi-MB media as base64."""
    url: str | None = None
    base64: str | None = None


class ValidateFaceRequest(BaseModel):
    # The five head positions captured during the liveness challenge. 'front'
    # is required; a session missing it cannot be judged at all.
    front: FaceAsset | None = None
    up: FaceAsset | None = None
    down: FaceAsset | None = None
    left: FaceAsset | None = None
    right: FaceAsset | None = None
    # Presence video and the INE portrait side. Both optional — the agent
    # degrades its verdict rather than erroring when they are absent.
    video: FaceAsset | None = None
    ineFront: FaceAsset | None = None


class FaceValidationCheck(BaseModel):
    name: str
    status: str = "CANNOT_ASSESS"             # PASS | FAIL | CANNOT_ASSESS
    detail: str = ""


class ValidateFaceResponse(BaseModel):
    isValid: bool
    confidence: float = 0.0
    # Richer signals for backend auditing — see the agent prompt/schema. All
    # optional so an older/degraded model response still validates.
    riskLevel: str = ""                       # LOW | MEDIUM | HIGH
    recommendedAction: str = "REVIEW_MANUALLY"  # APPROVE | REVIEW_MANUALLY | REJECT
    overallAssessment: str = ""
    checks: list[FaceValidationCheck] = []
    observedFeatures: dict = {}
    presentationAttackDetected: bool = False
    identityConsistencyScore: float = 0.0     # same person across poses
    ineSimilarityScore: float = 0.0           # that person vs. the INE
    livenessScore: float = 0.0                # real live human
    failureReasons: list[str] = []
    # Which assets actually reached the model, so a caller can tell a genuine
    # "failed validation" from "we only sent it two of the five poses".
    assetsEvaluated: list[str] = []


async def _resolve_asset(asset: FaceAsset | None) -> bytes | None:
    if asset is None:
        return None
    return await _resolve_image(asset.url, asset.base64)


@app.post("/validate-face", response_model=ValidateFaceResponse)
async def validate_face(req: ValidateFaceRequest) -> ValidateFaceResponse:
    """Reviews a whole onboarding evidence set at once: the five liveness head
    positions, the presence video, and the INE portrait.

    This is deliberately a second opinion, not a replacement for the on-device
    face-api.js check. That one compares two descriptors and cannot tell a live
    person from a phone held up to the camera, nor notice that all five "poses"
    are the same frame. Sending the whole set to a vision model catches exactly
    those cross-asset inconsistencies.
    """
    poses = {
        "front": req.front,
        "up": req.up,
        "down": req.down,
        "left": req.left,
        "right": req.right,
    }

    parts = []
    evaluated: list[str] = []

    for pose, asset in poses.items():
        data = await _resolve_asset(asset)
        if not data:
            continue
        parts.append(Part(text=f"{pose.upper()} face photo (labelled head position: {pose})."))
        parts.append(Part.from_bytes(data=data, mime_type="image/jpeg"))
        evaluated.append(pose)

    if "front" not in evaluated:
        print("[validate-face] REJECTED at input: no front face photo supplied")
        raise HTTPException(status_code=400, detail="front face photo is required")

    ine_bytes = await _resolve_asset(req.ineFront)
    if ine_bytes:
        parts.append(Part(text="INE portrait side (the government ID to match against)."))
        parts.append(Part.from_bytes(data=ine_bytes, mime_type="image/jpeg"))
        evaluated.append("ineFront")

    video_bytes = await _resolve_asset(req.video)
    if video_bytes:
        parts.append(Part(text="PRESENCE VIDEO recorded during the same session."))
        parts.append(Part.from_bytes(data=video_bytes, mime_type="video/mp4"))
        evaluated.append("video")

    started_at = time.monotonic()
    print(f"[validate-face] START assetsEvaluated={evaluated}")

    user_id = f"facevalidation-{uuid.uuid4()}"
    session = await _session_service.create_session(
        app_name="loan_agents_face",
        user_id=user_id,
        session_id=str(uuid.uuid4()),
        state={"face_validation_result": "{}"},
    )

    message = Content(role="user", parts=parts)
    async for event in _face_validation_runner.run_async(
        user_id=user_id, session_id=session.id, new_message=message
    ):
        if event.is_final_response() and event.content:
            pass  # final text is read from session state via output_key

    updated = await _session_service.get_session(
        app_name="loan_agents_face", user_id=user_id, session_id=session.id
    )
    elapsed_ms = int((time.monotonic() - started_at) * 1000)
    raw = updated.state.get("face_validation_result", "{}")
    try:
        result = json.loads(_strip_json_fences(raw)) if isinstance(raw, str) else raw
    except json.JSONDecodeError:
        result = {}

    # Fail closed. An unparseable or empty model response must not read as a
    # passed identity check.
    checks = [
        FaceValidationCheck(
            name=c.get("name", ""),
            status=str(c.get("status", "CANNOT_ASSESS")),
            detail=c.get("detail", ""),
        )
        for c in result.get("checks", [])
        if isinstance(c, dict)
    ]
    if not result:
        # Total failure — a human must look, don't silently reject or approve.
        print(
            f"[validate-face] NO RESULT ({elapsed_ms}ms) — agent returned "
            f"unusable output; raw={str(raw)[:300]!r} → REVIEW_MANUALLY"
        )
        return ValidateFaceResponse(
            isValid=False,
            confidence=0.0,
            riskLevel="HIGH",
            recommendedAction="REVIEW_MANUALLY",
            overallAssessment="Validation agent returned no usable result.",
            checks=checks,
            failureReasons=["Validation agent returned no usable result."],
            assetsEvaluated=evaluated,
        )

    # The verdict, for audit. This is a loan-gating KYC decision — log the
    # outcome, the three independent scores, the non-passing checks (FAIL vs
    # CANNOT_ASSESS kept distinct), and the reasons, so any approval/rejection
    # is traceable server-side without re-running the model.
    print(
        "[validate-face] VERDICT " + json.dumps({
            "elapsedMs": elapsed_ms,
            "isValid": bool(result.get("isValid", False)),
            "confidence": result.get("confidence"),
            "riskLevel": result.get("riskLevel"),
            "recommendedAction": result.get("recommendedAction"),
            "presentationAttackDetected": bool(result.get("presentationAttackDetected", False)),
            "identityConsistencyScore": result.get("identityConsistencyScore"),
            "ineSimilarityScore": result.get("ineSimilarityScore"),
            "livenessScore": result.get("livenessScore"),
            "assetsEvaluated": evaluated,
            "failChecks": [c.name for c in checks if c.status == "FAIL"],
            "cannotAssessChecks": [c.name for c in checks if c.status == "CANNOT_ASSESS"],
            "failureReasons": result.get("failureReasons", []),
        }, ensure_ascii=False)
    )

    observed = result.get("observedFeatures", {})
    return ValidateFaceResponse(
        isValid=bool(result.get("isValid", False)),
        confidence=float(result.get("confidence", 0.0) or 0.0),
        riskLevel=str(result.get("riskLevel", "") or ""),
        recommendedAction=str(result.get("recommendedAction", "REVIEW_MANUALLY") or "REVIEW_MANUALLY"),
        overallAssessment=str(result.get("overallAssessment", "") or ""),
        checks=checks,
        observedFeatures=observed if isinstance(observed, dict) else {},
        presentationAttackDetected=bool(result.get("presentationAttackDetected", False)),
        identityConsistencyScore=float(result.get("identityConsistencyScore", 0.0) or 0.0),
        ineSimilarityScore=float(result.get("ineSimilarityScore", 0.0) or 0.0),
        livenessScore=float(result.get("livenessScore", 0.0) or 0.0),
        failureReasons=result.get("failureReasons", []),
        assetsEvaluated=evaluated,
    )


class ValidateTransferEvidenceRequest(BaseModel):
    evidenceUrl: str | None = None
    evidenceBase64: str | None = None
    expectedAmountMXN: float
    expectedTransferDate: str
    expectedBankFrom: str | None = None
    expectedBeneficiaryName: str
    expectedClaveRastreo: str | None = None


class EvidenceCheck(BaseModel):
    name: str
    status: str = "CANNOT_ASSESS"   # PASS | FAIL | CANNOT_ASSESS
    detail: str = ""


class ValidateTransferEvidenceResponse(BaseModel):
    isValid: bool
    confidence: float = 0.0
    recommendedAction: str = "REVIEW_MANUALLY"   # APPROVE | REVIEW_MANUALLY | REJECT
    overallAssessment: str = ""
    checks: list[EvidenceCheck] = []
    extractedAmount: str = ""
    extractedTransferDate: str = ""
    extractedBankFrom: str = ""
    extractedBeneficiaryName: str = ""
    extractedClaveRastreo: str = ""
    mismatches: list[str] = []
    failureReasons: list[str] = []


@app.post("/validate-transfer-evidence", response_model=ValidateTransferEvidenceResponse)
async def validate_transfer_evidence(req: ValidateTransferEvidenceRequest) -> ValidateTransferEvidenceResponse:
    """Compares a comprobante photo against the DECLARED transfer details
    (amount/date/bank/beneficiary/clave de rastreo). Advisory only — this
    never activates a loan; the borrower's own confirmation (D5) still does
    that. A failure here should route to manual review, not silently pass."""
    evidence_bytes = await _resolve_image(req.evidenceUrl, req.evidenceBase64)
    if not evidence_bytes:
        raise HTTPException(status_code=400, detail="evidenceUrl or evidenceBase64 is required")

    context = {
        "expectedAmountMXN": req.expectedAmountMXN,
        "expectedTransferDate": req.expectedTransferDate,
        "expectedBankFrom": req.expectedBankFrom,
        "expectedBeneficiaryName": req.expectedBeneficiaryName,
        "expectedClaveRastreo": req.expectedClaveRastreo,
    }
    parts = [
        Part(text=f"Context: {json.dumps(context)}"),
        Part(text="Comprobante photo is attached below."),
        Part.from_bytes(data=evidence_bytes, mime_type="image/jpeg"),
    ]
    message = Content(role="user", parts=parts)

    user_id = f"evidence-{uuid.uuid4()}"
    session = await _session_service.create_session(
        app_name="loan_agents_evidence",
        user_id=user_id,
        session_id=str(uuid.uuid4()),
        state={"transfer_evidence_result": "{}"},
    )

    async for event in _evidence_runner.run_async(user_id=user_id, session_id=session.id, new_message=message):
        if event.is_final_response() and event.content:
            pass  # final text is read from session state via output_key below

    updated = await _session_service.get_session(app_name="loan_agents_evidence", user_id=user_id, session_id=session.id)
    raw = updated.state.get("transfer_evidence_result", "{}")
    try:
        result = json.loads(_strip_json_fences(raw)) if isinstance(raw, str) else raw
    except json.JSONDecodeError:
        result = {}

    if not result:
        # Fail closed, same convention as /validate-face — an unusable model
        # response must not read as a passed evidence check.
        return ValidateTransferEvidenceResponse(
            isValid=False,
            recommendedAction="REVIEW_MANUALLY",
            overallAssessment="Validation agent returned no usable result.",
            failureReasons=["Validation agent returned no usable result."],
        )

    checks = [
        EvidenceCheck(name=c.get("name", ""), status=str(c.get("status", "CANNOT_ASSESS")), detail=c.get("detail", ""))
        for c in result.get("checks", []) if isinstance(c, dict)
    ]
    return ValidateTransferEvidenceResponse(
        isValid=bool(result.get("isValid", False)),
        confidence=float(result.get("confidence", 0.0) or 0.0),
        recommendedAction=str(result.get("recommendedAction", "REVIEW_MANUALLY") or "REVIEW_MANUALLY"),
        overallAssessment=str(result.get("overallAssessment", "") or ""),
        checks=checks,
        extractedAmount=str(result.get("extractedAmount", "") or ""),
        extractedTransferDate=str(result.get("extractedTransferDate", "") or ""),
        extractedBankFrom=str(result.get("extractedBankFrom", "") or ""),
        extractedBeneficiaryName=str(result.get("extractedBeneficiaryName", "") or ""),
        extractedClaveRastreo=str(result.get("extractedClaveRastreo", "") or ""),
        mismatches=result.get("mismatches", []),
        failureReasons=result.get("failureReasons", []),
    )


class ExtractTransferRequest(BaseModel):
    evidenceUrl: str | None = None
    evidenceBase64: str | None = None


class ExtractTransferResponse(BaseModel):
    isTransferReceipt: bool = False
    confidence: float = 0.0
    amountMXN: float = 0.0
    claveRastreo: str = ""
    transferDate: str = ""
    bankFrom: str = ""
    issues: list[str] = []
    needsReview: bool = True


@app.post("/transfers/extract-evidence", response_model=ExtractTransferResponse)
async def extract_transfer_evidence(req: ExtractTransferRequest) -> ExtractTransferResponse:
    """Reads a SPEI receipt to pre-fill the cashier's form. Advisory only: it never
    credits money, and anything unreadable comes back empty with needsReview=true."""
    evidence_bytes = await _resolve_image(req.evidenceUrl, req.evidenceBase64)
    if not evidence_bytes:
        raise HTTPException(status_code=400, detail="evidenceUrl or evidenceBase64 is required")

    message = Content(role="user", parts=[
        Part.from_bytes(data=evidence_bytes, mime_type="image/jpeg"),
        Part(text="Lee este comprobante de transferencia."),
    ])
    user_id = f"transfer-{uuid.uuid4()}"
    session = await _session_service.create_session(
        app_name="loan_agents_transfer", user_id=user_id, state={"transfer_extraction_result": "{}"},
    )
    async for _event in _transfer_extraction_runner.run_async(
            user_id=user_id, session_id=session.id, new_message=message):
        pass
    updated = await _session_service.get_session(
        app_name="loan_agents_transfer", user_id=user_id, session_id=session.id)
    raw = updated.state.get("transfer_extraction_result", "{}")
    try:
        result = json.loads(_strip_json_fences(raw)) if isinstance(raw, str) else raw
    except json.JSONDecodeError:
        result = {}
    return ExtractTransferResponse(**review_extraction(result or {}, datetime.now(timezone(timedelta(hours=-7))).date()))


class CashRegisterReviewRequest(BaseModel):
    companyId: int


class CashRegisterReviewResponse(BaseModel):
    status: str = "unavailable"          # balanced | discrepancy | unavailable
    differenceAmount: float = 0.0
    severity: str = "none"               # none | minor | moderate | severe
    explanation: str = ""
    suggestedActions: list[str] = []


@app.post("/cash-register/review-closeout", response_model=CashRegisterReviewResponse)
async def review_cash_register_closeout(req: CashRegisterReviewRequest) -> CashRegisterReviewResponse:
    """Advisory review of a company's cash register daily summary — flags
    whether expected vs. physical cash balances. Never opens, closes, or
    adjusts the register itself; that stays a human action in the app."""
    user_id = f"cashregister-{req.companyId}-{uuid.uuid4()}"
    session = await _session_service.create_session(
        app_name="loan_agents_cash_register",
        user_id=user_id,
        session_id=str(uuid.uuid4()),
        state={"cash_register_review": "{}"},
    )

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


class ExpenseCategorizeRequest(BaseModel):
    companyId: int
    description: str
    total: float
    paymentMethod: str = ""


class ExpenseCategorizeResponse(BaseModel):
    suggestedCategory: str = "Otro"
    isAnomaly: bool = False
    anomalyReason: str | None = None
    confidence: float = 0.0


@app.post("/expenses/categorize", response_model=ExpenseCategorizeResponse)
async def categorize_expense(req: ExpenseCategorizeRequest) -> ExpenseCategorizeResponse:
    """Suggests a category for a new expense and flags likely duplicates or
    unusually high amounts against recent history. Advisory only — never
    creates or edits the expense itself."""
    user_id = f"expense-{req.companyId}-{uuid.uuid4()}"
    session = await _session_service.create_session(
        app_name="loan_agents_expense",
        user_id=user_id,
        session_id=str(uuid.uuid4()),
        state={"expense_categorization": "{}"},
    )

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


class ExtractTicketRequest(BaseModel):
    ticketUrl: str | None = None
    ticketBase64: str | None = None
    # When given, the merchant and each line are matched against this
    # company's existing suppliers/products (suggestions only).
    companyId: int | None = None


class MatchCandidate(BaseModel):
    id: int | None = None
    name: str = ""
    score: float = 0.0


class RecordMatch(BaseModel):
    # MATCHED: one clear existing record, id/name set.
    # AMBIGUOUS: plausible candidates, user must pick one.
    # NEW: nothing plausible — offer "Nuevo proveedor" / "Agregar producto".
    # UNAVAILABLE: no companyId, nothing to match, or the backend lookup failed.
    status: str = UNAVAILABLE
    id: int | None = None
    name: str = ""
    score: float = 0.0
    candidates: list[MatchCandidate] = []


class TicketLineItemOut(BaseModel):
    code: str = ""             # store item code printed with the line ("" if none)
    name: str = ""             # description without that code
    quantity: float = 1.0
    unitPrice: float = 0.0
    lineTotal: float = 0.0     # printed amount, before the promotion
    discount: float = 0.0      # promotion folded in from the line below (positive)
    needsReview: bool = False
    productMatch: RecordMatch = RecordMatch()


class ProposalCandidate(BaseModel):
    id: int | None = None
    name: str = ""
    score: float = 0.0


class ProposalSupplier(BaseModel):
    # use: register against the matched supplier. create: register a new one named `name`.
    # choose: the person must pick (ambiguous / unavailable) — never auto-selected.
    action: str = "choose"
    supplierId: int | None = None
    name: str = ""
    candidates: list[ProposalCandidate] = []


class ProposalLine(BaseModel):
    index: int = 0
    ticketName: str = ""
    code: str = ""             # item code read off the ticket; saved as the new product's barCode
    quantity: float = 1.0
    unitCost: float = 0.0      # purchase cost PER UNIT, after the promotion
    lineTotal: float = 0.0     # net: printed amount − discount
    discount: float = 0.0
    action: str = "choose"     # use | create | choose
    productId: int | None = None
    name: str = ""
    candidates: list[ProposalCandidate] = []
    needsReview: bool = False
    # Presentation read off the ticket text ("45/500ML" → 45, 500, "ml"); quantity and
    # unitCost above stay per pack. 1 / 0.0 / "" when the text does not say.
    unitsPerPack: int = 1
    netContent: float = 0.0
    unitOfMeasure: str = ""


class TicketProposal(BaseModel):
    supplier: ProposalSupplier = ProposalSupplier()
    lines: list[ProposalLine] = []
    paymentMethod: str = ""
    paymentDate: str = ""
    ticketTotal: float = 0.0


class TicketVerdict(BaseModel):
    ready: bool = False
    reasons: list[str] = []


class ExtractTicketResponse(BaseModel):
    isPurchaseTicket: bool = False
    confidence: float = 0.0
    merchantName: str = ""
    merchantRfc: str = ""
    ticketNumber: str = ""
    ticketDate: str = ""              # ISO YYYY-MM-DD, "" when unreadable/invalid
    currency: str = "MXN"
    subtotal: float = 0.0
    tax: float = 0.0
    total: float = 0.0
    # Pre-selects the form's "Método de Pago": exactly "Efectivo", "Tarjeta" or
    # "Transferencia" (the dropdown/ledger values), or "" when the ticket shows
    # none or a type the form lacks (cheque). paymentType keeps credit vs. debit.
    paymentMethod: str = ""
    paymentType: str = "NO_VISIBLE"   # raw enum from the agent
    paymentTypeRaw: str = ""          # payment wording exactly as printed
    cardLast4: str = ""
    supplierMatch: RecordMatch = RecordMatch()
    lineItems: list[TicketLineItemOut] = []
    unreadableFields: list[str] = []
    notes: list[str] = []
    # Server-side checks (agents/ticket_extraction/reconcile.py).
    itemsTotal: float = 0.0
    totalMatchesItems: bool | None = None
    issues: list[str] = []
    needsReview: bool = True
    # The operation to register, decided here (agents/ticket_extraction/proposal.py):
    # the POS only displays it and applies the person's edits.
    proposal: TicketProposal | None = None
    verdict: TicketVerdict | None = None


def _sniff_image_mime(data: bytes) -> str:
    if data.startswith(b"\x89PNG"):
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "image/jpeg"


def _build_ticket_response(
    result: dict,
    supplier_match: RecordMatch | None = None,
    product_matches: list[RecordMatch] | None = None,
) -> ExtractTicketResponse:
    """Post-processing between the model's JSON and the API response: code-side
    checks (reconcile), payment label, date blanking. Pure — no I/O."""
    normalize_line_items(result)
    checks = reconcile(result)
    payment_type = str(result.get("paymentType", "NO_VISIBLE") or "NO_VISIBLE")
    merchant_name = str(result.get("merchantName", "") or "")
    raw_items = result["lineItems"]
    supplier_match = supplier_match or RecordMatch()
    if product_matches is None:
        product_matches = [RecordMatch() for _ in raw_items]

    response = ExtractTicketResponse(
        isPurchaseTicket=bool(result.get("isPurchaseTicket", False)),
        confidence=float(result.get("confidence", 0.0) or 0.0),
        merchantName=merchant_name,
        merchantRfc=str(result.get("merchantRfc", "") or ""),
        ticketNumber=str(result.get("ticketNumber", "") or ""),
        ticketDate=checks["ticketDate"],
        currency=str(result.get("currency", "MXN") or "MXN"),
        subtotal=float(result.get("subtotal", 0.0) or 0.0),
        tax=float(result.get("tax", 0.0) or 0.0),
        total=float(result.get("total", 0.0) or 0.0),
        paymentMethod=payment_label(payment_type),
        paymentType=payment_type,
        paymentTypeRaw=str(result.get("paymentTypeRaw", "") or ""),
        cardLast4=str(result.get("cardLast4", "") or "")[-4:],
        supplierMatch=supplier_match,
        lineItems=[
            TicketLineItemOut(
                code=i["code"],
                name=i["name"],
                quantity=float(i.get("quantity", 1.0) or 0.0),
                unitPrice=float(i.get("unitPrice", 0.0) or 0.0),
                lineTotal=float(i.get("lineTotal", 0.0) or 0.0),
                discount=float(i.get("discount", 0.0) or 0.0),
                needsReview=bool(i.get("needsReview", False)),
                productMatch=match,
            )
            for i, match in zip(raw_items, product_matches)
        ],
        unreadableFields=[str(f) for f in result.get("unreadableFields", [])],
        notes=[str(n) for n in result.get("notes", [])],
        itemsTotal=checks["itemsTotal"],
        totalMatchesItems=checks["totalMatchesItems"],
        issues=checks["issues"],
        needsReview=checks["needsReview"],
    )
    data = response.model_dump()
    proposal = build_proposal(data)
    response.proposal = TicketProposal(**proposal)
    response.verdict = TicketVerdict(**evaluate(data, proposal))
    return response


async def _extract_ticket_raw(ticket_bytes: bytes) -> tuple[object, dict]:
    """Runs the ticket agent on an image. Returns (raw, parsed): raw is exactly
    what the model left in session state (str or dict), parsed is that as a dict
    ({} when unusable). Split out so ticket_eval/ can record the model's own
    output before any of our post-processing touches it."""
    user_id = f"ticket-{uuid.uuid4()}"
    session = await _session_service.create_session(
        app_name="loan_agents_ticket",
        user_id=user_id,
        session_id=str(uuid.uuid4()),
        state={"ticket_extraction_result": "{}"},
    )
    message = Content(role="user", parts=[
        Part(text="Expense ticket photo is attached below."),
        Part.from_bytes(data=ticket_bytes, mime_type=_sniff_image_mime(ticket_bytes)),
    ])
    async for event in _ticket_extraction_runner.run_async(user_id=user_id, session_id=session.id, new_message=message):
        if event.is_final_response() and event.content:
            pass  # final text is read from session state via output_key below

    updated = await _session_service.get_session(app_name="loan_agents_ticket", user_id=user_id, session_id=session.id)
    raw = updated.state.get("ticket_extraction_result", "{}")
    try:
        result = json.loads(_strip_json_fences(raw)) if isinstance(raw, str) else raw
    except json.JSONDecodeError:
        result = {}
    if not isinstance(result, dict):
        return raw, {}
    # With output_schema, ADK leaves enum members (str subclasses) in state;
    # str() on one gives "PaymentType.EFECTIVO". A JSON round-trip reduces
    # them to plain strings so everything downstream sees the schema's values.
    return raw, json.loads(json.dumps(result, default=str))


@app.post("/expenses/extract-ticket", response_model=ExtractTicketResponse)
async def extract_expense_ticket(req: ExtractTicketRequest) -> ExtractTicketResponse:
    """Reads an expense ticket photo and returns merchant, date, total, type of
    payment and per-product lines to pre-fill Nuevo Egreso. Advisory only —
    never creates the expense. Totals/dates are re-checked in code, and
    anything unreadable or inconsistent comes back in `issues` with
    needsReview=true rather than as a silently wrong value."""
    ticket_bytes = await _resolve_image(req.ticketUrl, req.ticketBase64)
    if not ticket_bytes:
        raise HTTPException(status_code=400, detail="ticketUrl or ticketBase64 is required")

    raw, result = await _extract_ticket_raw(ticket_bytes)

    if not result:
        return _build_ticket_response(result)

    merchant_name = str(result.get("merchantName", "") or "")
    raw_items = normalize_line_items(result)

    supplier_match = RecordMatch()
    product_matches = [RecordMatch() for _ in raw_items]
    if req.companyId is not None:
        # Lookups are blocking HTTP calls; run them off the event loop, and
        # never let a backend hiccup fail an otherwise good extraction.
        suppliers, products = await asyncio.gather(
            asyncio.to_thread(list_suppliers, req.companyId),
            asyncio.to_thread(list_products, req.companyId),
            return_exceptions=True,
        )
        if isinstance(suppliers, Exception):
            logger.warning("extract-ticket: supplier lookup failed: %s", suppliers)
        else:
            supplier_match = RecordMatch(**match_supplier(merchant_name, suppliers))
        if isinstance(products, Exception):
            logger.warning("extract-ticket: product lookup failed: %s", products)
        else:
            product_matches = [RecordMatch(**match_product(i["name"], products, i["code"])) for i in raw_items]

    return _build_ticket_response(result, supplier_match, product_matches)


# ── Product label reading — POST /products/extract-label ─────────────────────
MAX_PRODUCT_PHOTOS = 3


class ProductPhoto(BaseModel):
    url: str | None = None
    base64: str | None = None


class ExtractProductLabelRequest(BaseModel):
    # 1-3 photos of the same product (front label, back label with barcode...).
    photos: list[ProductPhoto]
    # When given, the result is checked against this company's products so the
    # form can warn "ya existe" instead of creating a duplicate.
    companyId: int | None = None


class ExtractProductLabelResponse(BaseModel):
    isProduct: bool = False
    confidence: float = 0.0
    brand: str = ""
    productName: str = ""
    variant: str = ""
    # brand + product + variant + net content, ready for the form's "Nombre".
    suggestedName: str = ""
    description: str = ""
    barCode: str = ""              # only when it passed the GTIN check digit
    netContent: float = 0.0
    unitOfMeasure: str = ""        # g | kg | ml | L | pz, "" when not read
    netContentRaw: str = ""
    expirationDate: str = ""       # ISO YYYY-MM-DD, "" when not legible
    expirationRaw: str = ""
    lotNumber: str = ""
    manufacturer: str = ""
    unreadableFields: list[str] = []
    notes: list[str] = []
    issues: list[str] = []         # Spanish, for the person reviewing
    needsReview: bool = True
    # Same barcode already registered (status MATCHED, matchedBy "barCode"),
    # or a likely same product by name (MATCHED/AMBIGUOUS, matchedBy "name").
    existingProduct: RecordMatch = RecordMatch()
    matchedBy: str = ""            # "barCode" | "name" | ""


async def _extract_product_label_raw(images: list[bytes]) -> dict:
    """Runs the product label agent on 1-3 photos; {} when unusable."""
    user_id = f"product-{uuid.uuid4()}"
    session = await _session_service.create_session(
        app_name="loan_agents_product",
        user_id=user_id,
        session_id=str(uuid.uuid4()),
        state={"product_extraction_result": "{}"},
    )
    parts = [Part(text=f"{len(images)} photo(s) of the SAME product are attached below.")]
    for n, img in enumerate(images, start=1):
        parts.append(Part(text=f"Photo {n}:"))
        parts.append(Part.from_bytes(data=img, mime_type=_sniff_image_mime(img)))
    message = Content(role="user", parts=parts)
    async for event in _product_extraction_runner.run_async(user_id=user_id, session_id=session.id, new_message=message):
        if event.is_final_response() and event.content:
            pass  # final text is read from session state via output_key below

    updated = await _session_service.get_session(app_name="loan_agents_product", user_id=user_id, session_id=session.id)
    raw = updated.state.get("product_extraction_result", "{}")
    try:
        result = json.loads(_strip_json_fences(raw)) if isinstance(raw, str) else raw
    except json.JSONDecodeError:
        result = {}
    if not isinstance(result, dict):
        return {}
    # Enum members -> plain strings (same reason as _extract_ticket_raw).
    return json.loads(json.dumps(result, default=str))


def _find_existing_product(checked: dict, products: list[dict]) -> tuple[RecordMatch, str]:
    """Exact barcode first (a GTIN identifies the product); otherwise the
    ticket agent's name matcher on the suggested name."""
    code = checked.get("barCode") or ""
    if code:
        for p in products:
            if str(p.get("barCode") or "").strip() == code:
                return RecordMatch(status="MATCHED", id=p.get("productId"), name=str(p.get("name") or ""), score=1.0), "barCode"
    name = checked.get("suggestedName") or ""
    if not name:
        return RecordMatch(), ""
    match = RecordMatch(**match_product(name, products))
    return match, ("name" if match.status in ("MATCHED", "AMBIGUOUS") else "")


@app.post("/products/extract-label", response_model=ExtractProductLabelResponse)
async def extract_product_label(req: ExtractProductLabelRequest) -> ExtractProductLabelResponse:
    """Reads photos of a physical product (front/back label) and returns brand,
    name, description, barcode, net content and expiration to pre-fill the POS
    "Nuevo Producto" form. Advisory only — never creates the product. The
    barcode check digit, unit and dates are verified in code; anything
    unreadable or inconsistent comes back in `issues` with needsReview=true."""
    photos = req.photos[:MAX_PRODUCT_PHOTOS]
    images = [b for b in await asyncio.gather(*(_resolve_image(p.url, p.base64) for p in photos)) if b]
    if not images:
        raise HTTPException(status_code=400, detail="at least one photo (url or base64) is required")

    result = await _extract_product_label_raw(images)
    if not result:
        return ExtractProductLabelResponse(issues=["No se pudo leer la etiqueta; intenta con otra foto."])

    checked = reconcile_product_label(result)
    existing, matched_by = RecordMatch(), ""
    if req.companyId is not None and checked["isProduct"]:
        try:
            products = await asyncio.to_thread(list_products, req.companyId)
        except Exception as exc:  # a lookup hiccup never fails a good reading
            logger.warning("extract-label: product lookup failed: %s", exc)
        else:
            existing, matched_by = _find_existing_product(checked, products)
            if matched_by == "barCode":
                checked["issues"].append(
                    f"Este código de barras ya está registrado como «{existing.name}» (#{existing.id}).")
                checked["needsReview"] = True

    return ExtractProductLabelResponse(**checked, existingProduct=existing, matchedBy=matched_by)


# ── Product web lookup — POST /products/web-lookup ──────────────────────────
class ProductWebLookupRequest(BaseModel):
    # One ticket line: the store, its item code and the description as printed.
    merchantName: str = ""
    code: str = ""
    ticketName: str = ""
    # When given, the result is matched against this company's products so the
    # app can offer the existing one instead of creating a duplicate.
    companyId: int | None = None
    # Where the buyer is: sources and the price are looked up for this country /
    # currency. Mexico is the default; other countries just send theirs.
    country: str = "MX"
    currency: str = "MXN"


class WebSource(BaseModel):
    title: str = ""
    url: str = ""


class ProductWebLookupResponse(BaseModel):
    found: bool = False
    # True only when the model confirmed the code AND the search returned sources.
    verified: bool = False
    codeConfirmed: bool = False
    fullName: str = ""
    suggestedName: str = ""      # brand + product + variant + size of ONE piece
    brand: str = ""
    productName: str = ""
    variant: str = ""
    # Generic kind in Spanish ("Detergente"): the app files the product under the
    # subcategory of that name (created under Productos if missing, on confirm).
    productType: str = ""
    description: str = ""
    netContent: float = 0.0      # per piece
    unitOfMeasure: str = ""      # g | kg | ml | L | pz | ""
    unitsPerPack: int = 1
    price: float = 0.0           # in `currency`; reference only, 0 when none
    currency: str = "MXN"
    sources: list[WebSource] = []
    existingProduct: RecordMatch = RecordMatch()
    issues: list[str] = []
    needsReview: bool = True


async def _web_lookup_raw(req: ProductWebLookupRequest) -> tuple[dict, list[dict]]:
    """Runs the web lookup agent; (parsed JSON or {}, search sources). The reply
    is read from THIS turn's events (never a stale session value) and the sources
    from the events' grounding metadata, not from what the model says."""
    user_id = f"product-web-{uuid.uuid4()}"
    session = await _session_service.create_session(
        app_name="loan_agents_product_web", user_id=user_id, session_id=str(uuid.uuid4()))
    query = json.dumps({"store": req.merchantName, "itemCode": req.code, "ticketDescription": req.ticketName,
                        "country": req.country, "currency": req.currency}, ensure_ascii=False)
    text, sources, seen = "", [], set()
    async for event in _product_web_lookup_runner.run_async(
            user_id=user_id, session_id=session.id, new_message=Content(role="user", parts=[Part(text=query)])):
        grounding = getattr(event, "grounding_metadata", None)
        for chunk in (getattr(grounding, "grounding_chunks", None) or []):
            web = getattr(chunk, "web", None)
            if web and web.uri and web.uri not in seen:
                seen.add(web.uri)
                sources.append({"title": web.title or "", "url": web.uri})
        if event.is_final_response() and event.content and event.content.parts:
            text = "".join(p.text or "" for p in event.content.parts if not getattr(p, "thought", False))
    try:
        parsed = json.loads(_strip_json_fences(text)) if text else {}
    except json.JSONDecodeError:
        logger.warning("web-lookup: reply was not JSON: %s", text[:300])
        parsed = {}
    return (parsed if isinstance(parsed, dict) else {}), sources


@app.post("/products/web-lookup", response_model=ProductWebLookupResponse)
async def product_web_lookup(req: ProductWebLookupRequest) -> ProductWebLookupResponse:
    """Searches the web for the product behind one ticket line (store item code +
    abbreviated description) and returns its full name, brand, content per piece
    and pieces per pack to pre-fill a new product. Advisory only — never creates
    the product; anything unconfirmed comes back in `issues` with needsReview."""
    code, ticket_name = req.code.strip(), req.ticketName.strip()
    if not code and not ticket_name:
        raise HTTPException(status_code=400, detail="code or ticketName is required")

    raw, sources = await _web_lookup_raw(req)
    checked = reconcile_web_lookup(raw, sources, parse_pack(ticket_name))

    existing = RecordMatch()
    if req.companyId is not None and checked["found"]:
        try:
            products = await asyncio.to_thread(list_products, req.companyId)
        except Exception as exc:  # a lookup hiccup never fails a good search
            logger.warning("web-lookup: product lookup failed: %s", exc)
        else:
            match = RecordMatch(**match_product(checked["suggestedName"] or checked["fullName"], products, code))
            if match.status == MATCHED:
                existing = match
                checked["issues"].append(f"Ya existe en tu catálogo como «{match.name}» (#{match.id}).")
                checked["needsReview"] = True

    return ProductWebLookupResponse(**checked, existingProduct=existing, currency=req.currency)


class ClientFollowUpSuggestionRequest(BaseModel):
    clientId: int
    companyId: int


class ClientFollowUpSuggestionResponse(BaseModel):
    suggestedAction: str = ""
    riskStatus: str = "on_track"   # on_track | at_risk | default
    reasoning: str = ""


@app.post("/clients/follow-up-suggestion", response_model=ClientFollowUpSuggestionResponse)
async def client_follow_up_suggestion(req: ClientFollowUpSuggestionRequest) -> ClientFollowUpSuggestionResponse:
    """Suggests the next follow-up action and a risk status for one client,
    based on their follow-up history and loan status. Advisory only — never
    contacts the client or writes a follow-up record itself."""
    user_id = f"followup-{req.clientId}-{uuid.uuid4()}"
    session = await _session_service.create_session(
        app_name="loan_agents_client_followup",
        user_id=user_id,
        session_id=str(uuid.uuid4()),
        state={"client_followup_suggestion": "{}"},
    )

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


class PosClientsSupportRequest(BaseModel):
    conversationId: int
    companyId: int
    message: str
    clientId: int | None = None


class PendingAction(BaseModel):
    capability: str
    fields: dict
    confirmationSummary: str


class PosClientsSupportResponse(BaseModel):
    reply: str
    pendingAction: PendingAction | None = None


@app.post("/support/pos-clients", response_model=PosClientsSupportResponse)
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


class PosIncomeSupportRequest(BaseModel):
    conversationId: int
    companyId: int
    message: str


class PosIncomeSupportResponse(BaseModel):
    reply: str
    pendingAction: PendingAction | None = None


@app.post("/support/pos-income", response_model=PosIncomeSupportResponse)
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


class PosExpensesSupportRequest(BaseModel):
    conversationId: int
    companyId: int
    message: str


class PosExpensesSupportResponse(BaseModel):
    reply: str
    pendingAction: PendingAction | None = None


@app.post("/support/pos-expenses", response_model=PosExpensesSupportResponse)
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


class PosAccountingSupportRequest(BaseModel):
    conversationId: int
    companyId: int
    message: str


class PosAccountingSupportResponse(BaseModel):
    reply: str


@app.post("/support/pos-accounting", response_model=PosAccountingSupportResponse)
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


class PosRewardsSupportRequest(BaseModel):
    conversationId: int
    companyId: int
    message: str
    clientId: int | None = None


class PosRewardsSupportResponse(BaseModel):
    reply: str


@app.post("/support/pos-rewards", response_model=PosRewardsSupportResponse)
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


class WhatsAppReservationsRequest(BaseModel):
    companyId: int
    companyName: str | None = None
    # The WhatsApp number the customer wrote to belongs to one branch
    # (smartloans_backend dbo.whatsappChannels).
    branchId: int | None = None
    branchName: str | None = None
    phone: str
    message: str
    customerName: str | None = None
    recentReservation: dict | None = None
    # The Click-to-WhatsApp ad that opened the chat ({headline, body,
    # sourceType}); only on the first message after the click.
    adReferral: dict | None = None
    # A location pin the customer shared in THIS message: {name, address} only —
    # the backend keeps the coordinates and attaches them itself.
    sharedLocation: dict | None = None
    # Whether the sender is a client of this company, checked by the backend by
    # phone: {"status": found|not_found|ambiguous|unavailable, "firstName"}.
    client: dict | None = None
    # What the team wrote to this customer since the agent's last reply (POS or
    # WhatsApp Business app, last 24 h): [{"text", "atUtc"}]. The agent never
    # sees those messages otherwise.
    staffMessages: list | None = None


class WhatsAppReservationsResponse(BaseModel):
    reply: str
    pendingAction: PendingAction | None = None
    # What the customer wants (agents/whatsapp_topic TOPICS); None when the
    # classifier failed or timed out. The backend stores it on the inbound
    # message for the POS "Lo que más preguntan" counts.
    topic: str | None = None
    # Where the chat stands after this reply, for the POS "Agente WhatsApp"
    # dashboard (the backend logs this whole response): a chat whose last
    # stage isn't "closed" or "handoff" didn't finalize. Computed here from
    # the reply text and the action — never chosen by the model.
    conversationStage: str = "open"
    # The customer's answer to "¿Te funcionó la respuesta?" ("yes"/"no"),
    # only on the turn that answers it.
    feedback: str | None = None
    # How the customer took the previous reply, for the dashboard: what they
    # said or did, not whether a feedback question was shown.
    #   explicit_positive / explicit_negative: answered "¿Te funcionó?" (1/2)
    #   implicit_positive: shows the previous ANSWER served — says what they'll
    #   do ("en un rato paso") or that they understood. A bare "gracias" or a
    #   goodbye is politeness: None. Also "no me sirve" → explicit_negative
    #   escalated: handed to a person this turn
    # None while the conversation just continues. A chat whose last outcome
    # is None (they stopped answering) is unresolved — never a success.
    outcome: str | None = None
    # Which agent answered: "company" (clients and everyday questions) or
    # "campaign" (non-clients writing about the campaign). Chosen by the route.
    route: str = "company"


_FEEDBACK_QUESTION = "te funcionó la respuesta"
_MORE_QUESTION = "hay algo más en lo que te pueda ayudar"
_YES_WORDS = {"1", "si", "sí", "sip", "simon", "ok", "va", "claro", "perfecto", "listo", "gracias", "👍"}
_NO_WORDS = {"2", "no", "nop", "nel"}


_OPTIONS_RE = re.compile(r"[ \t]*\n*[ \t]*1\.\s*S[ií]\s*\n\s*2\.\s*No\b[ \t]*")
_CLOSING_RE = re.compile(r"¿(te funcionó la respuesta|hay algo más en lo que te pueda ayudar)[^?\n]*\?", re.IGNORECASE)
_CLOSING_EXACT = {"te funcionó la respuesta": "¿Te funcionó la respuesta?",
                  "hay algo más en lo que te pueda ayudar": "¿Hay algo más en lo que te pueda ayudar?"}


def _drop_dangling(text: str) -> str:
    """"Mientras esperas," left alone once its question moved or went away
    (seen 4 times in 10 live runs, 2026-11-07)."""
    return re.sub(r"(?:^|(?<=[.!?\n]))[^.!?\n]*,\s*$", "", text).strip()


def _fix_closing_options(reply: str) -> str:
    """The dashboard (sp_whatsappAgentDashboard) matches the two closing
    questions word for word and reads "1. Sí / 2. No" as the answer to them,
    but Gemini sometimes adds words ("…ayudar, Gilberto?") or numbers other
    offers ("¿te paso con alguien?"). Put each closing question back to its
    exact text, last, with the options under it, and drop the options elsewhere."""
    text = _OPTIONS_RE.sub("", reply)
    asked = [_CLOSING_EXACT[m.group(1).lower()] for m in _CLOSING_RE.finditer(text)]
    if not asked:
        return _drop_dangling(re.sub(r"\n{3,}", "\n\n", text).strip())
    # One closing question, always last: written mid-paragraph, its options
    # ended up inside the sentence ("2. No Si gustas…").
    text = _drop_dangling(re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]{2,}", " ", _CLOSING_RE.sub("", text))).strip())
    return (text + "\n\n" if text else "") + asked[-1] + "\n1. Sí\n2. No"


def _answer_kind(message: str) -> str | None:
    """"yes"/"no" for a short reply to a 1/2 question, else None."""
    words = re.sub(r"[^\w\s👍]", " ", (message or "").lower()).split()
    if not words or len(words) > 4:
        return None
    if words[0] in _NO_WORDS:
        return "no"
    if words[0] in _YES_WORDS or "👍" in message:
        return "yes"
    return None


def _conversation_stage(prev_reply: str, message: str, reply: str,
                        capability: str | None) -> tuple[str, str | None]:
    prev, low = (prev_reply or "").lower(), (reply or "").lower()
    feedback = _answer_kind(message) if _FEEDBACK_QUESTION in prev else None
    if capability == "REQUEST_HUMAN":
        return "handoff", feedback
    if capability == "CREATE_RESERVATION":
        return "awaiting_confirmation", feedback
    if _FEEDBACK_QUESTION in low:
        return "feedback_asked", feedback
    if _MORE_QUESTION in low:
        return "more_asked", feedback
    # A goodbye: the customer said thanks/bye (not a "no" to "¿Te funcionó?"),
    # or declined more help, and the reply asks nothing.
    if "?" not in low and _closes_chat(prev_reply, message):
        return "closed", feedback
    if "?" not in low and "?" in prev and _answer_kind(message) == "no" and _FEEDBACK_QUESTION not in prev:
        return "closed", feedback
    return "open", feedback


# Goodbyes are told apart in code, not by the model: Gemini kept answering
# "Dios la bendiga, buenas noches" with "¿Hay algo más…?" and a promotion
# (2026-11-07). A message counts only if EVERY word is a courtesy word, so
# "gracias, ¿y el sábado abren?" is still a question.
_THANKS = {"gracias", "gracia", "grcia", "grcias", "gracis", "grasias", "grax", "grasia"}
_ACK_WORDS = _THANKS | {"ok", "okey", "okay", "oki", "va", "sale", "igualmente", "igual", "listo",
                        "perfecto", "bueno", "si", "sí", "claro", "excelente", "muchas", "mil", "bien",
                        "esta", "está", "asi", "así", "👍", "🙏"}
_FAREWELL_WORDS = _ACK_WORDS | {
    "muchísimas", "muchisimas", "buenas", "buena", "buen", "noches", "noche", "tardes", "tarde", "dias",
    "días", "dia", "día", "hasta", "mañana", "manana", "luego", "pronto", "nos", "vemos", "bye", "bay",
    "bai", "adios", "adiós", "chao", "chau", "que", "qué", "dios", "la", "le", "lo", "te", "les", "los",
    "bendiga", "bendice", "siempre", "ti", "usted", "a", "no", "muy", "amable", "amables", "es", "todo",
    "eso", "seria", "sería", "sera", "será", "saludos", "cuidese", "cuídese", "cuidate", "cuídate",
    "gusto", "un", "una", "el", "y", "o", "como", "de", "nada", "descanse", "descansa", "feliz", "fin",
    "semana", "por", "su", "tu", "atencion", "atención", "ayuda", "servicio", "ah"}
_CLOSING_ONLY_WORDS = _FAREWELL_WORDS - _ACK_WORDS - {
    "muchísimas", "muchisimas", "la", "le", "lo", "te", "les", "los", "a", "no", "es", "eso", "un",
    "una", "el", "y", "o", "como", "de", "que", "qué", "su", "tu", "por", "ti", "usted", "muy", "todo",
    "ah"}


def _courtesy_words(message: str) -> list[str] | None:
    """The message's words when it is ONLY courtesy (no question), else None."""
    text = (message or "").lower()
    if "?" in text or "¿" in text:
        return None
    words = re.sub(r"[^\w\s👍🙏]", " ", text).replace("👍", " 👍 ").replace("🙏", " 🙏 ").split()
    # "graciaas", "okk", "siii": stretched letters and typos are still thanks.
    words = [re.sub(r"([a-záéíóúñ])\1+", r"\1", w) for w in words]
    return words if words and len(words) <= 14 and all(w in _FAREWELL_WORDS for w in words) else None


def _is_ack(message: str) -> bool:
    """"ok", "gracias", "👍", a ❤️ — nothing to answer once the chat is closed."""
    if _is_reaction(message):
        return True
    words = _courtesy_words(message)
    return bool(words) and len(words) <= 3 and all(w in _ACK_WORDS for w in words)


def _has_thanks(message: str) -> bool:
    words = re.sub(r"[^\w\s]", " ", (message or "").lower()).split()
    return any(re.sub(r"([a-záéíóúñ])\1+", r"\1", w) in _THANKS for w in words)


def _is_closing_thanks(message: str) -> bool:
    """In a chat that already ended: thanks with a comment and no question —
    "Gracias y felicidades por pensar que será pronto" — needs no answer."""
    text = message or ""
    return "?" not in text and "¿" not in text and len(text.split()) <= 15 and _has_thanks(text)


def _is_reaction(message: str) -> bool:
    """A WhatsApp reaction, or a message of only emojis: never a question."""
    text = (message or "").strip()
    return text == "[reaction]" or (bool(text) and not re.search(r"[\w?¿]", text))


def _is_farewell(message: str) -> bool:
    """Thanks or a goodbye and nothing else: "Dios la bendiga, nos vemos", "Es todo mañana, gracias"."""
    words = _courtesy_words(message)
    return bool(words) and any(w in _CLOSING_ONLY_WORDS or w in _THANKS for w in words) \
        or bool(words) and len(words) >= 2 and "bien" in words


_NAME_PART = re.compile(r"^[a-záéíóúüñ][a-záéíóúüñ'.-]{0,14}$", re.IGNORECASE)


def _clean_customer_name(name: str | None) -> str | None:
    """The WhatsApp profile name if it reads as a person's name, else None.
    "salvadoorvalenzuela" (a username) was used to greet a customer; one
    unreadable word drops the whole name, so the agent just doesn't use one."""
    parts = re.sub(r"[^\w\s'.-]", " ", name or "").split()
    if not parts or len(parts) > 4 or not all(_NAME_PART.match(p) for p in parts):
        return None
    if all(p.islower() for p in parts):
        parts = [p[:1].upper() + p[1:] for p in parts]
    return " ".join(parts)


def _closes_chat(prev_reply: str, message: str) -> bool:
    """The customer is ending the chat. Not a "no" to "¿Te funcionó?": it didn't
    work. "Sí, muy bien, gracias" to "¿algo más?" is thanks, not a request
    (a customer who wants more says what, or just "sí")."""
    if not _is_farewell(message):
        return False
    prev = (prev_reply or "").lower()
    if _FEEDBACK_QUESTION in prev and _answer_kind(message) == "no":
        return False
    return True


def _message_outcome(prev_reply: str, message: str, capability: str | None,
                     classified: str | None) -> str | None:
    """Explicit answers and hand-offs are decided here. Whether a message shows
    the previous answer served ("en un rato paso") is the classifier's call,
    made against that answer: a bare "gracias" or goodbye is politeness, not
    success, so code never infers implicit_positive from courtesy words."""
    if capability == "REQUEST_HUMAN":
        return "escalated"
    if _FEEDBACK_QUESTION in (prev_reply or "").lower() and _answer_kind(message):
        return "explicit_positive" if _answer_kind(message) == "yes" else "explicit_negative"
    return classified


# Chats whose last reply was a goodbye: a later bare "ok" gets no answer at all
# (the backend sends nothing for an empty reply). In process, like the sessions.
_CLOSED_WHATSAPP_CHATS: set[str] = set()
# Chats handed to a person (a complaint, a closed branch): no promotions in them
# unless the customer asks — 3 of 5 live goodbyes still sold the 2x1 to a
# customer standing outside a closed branch, despite the prompt (2026-11-07).
_HANDOFF_WHATSAPP_CHATS: set[str] = set()
_ANY_MORE_QUESTION = re.compile(r"¿[^?¿]*\balgo más\b[^?¿]*\?", re.IGNORECASE)
# "Te responderán por aquí", "Ya pasé tu mensaje al equipo": a promise that a
# person will follow up. Gemini made one without proposing REQUEST_HUMAN in 1
# of 3 live runs (2026-11-07), so nobody was told — the route makes it true.
_PROMISES_A_PERSON = re.compile(
    r"(equipo|alguien|una persona|encargad\w*|personal)[^.?!\n]{0,90}"
    r"(contact\w*|respond\w*|comunic\w*|avis\w*|atender\w*|atiend\w*|escrib\w*|revis\w*)"
    r"|(pas[eéo]|pasar|notifiqu\w*|notifiqué|avis[eé]) (tu|su) (mensaje|caso|aviso|reporte)", re.IGNORECASE)


def _promises_a_person(reply: str) -> bool:
    """A statement (not an offer like "¿te paso con alguien?") that a person will follow up."""
    sentences = re.split(r"(?<=[.!?])\s+|\n+", reply or "")
    return any(_PROMISES_A_PERSON.search(s) and "?" not in s for s in sentences)
_GOODBYE_FALLBACK = "¡Con gusto! Que estés muy bien. 😊"
_PROMO_SENTENCE = re.compile(r"[^.!?\n]*\b(promo\w*|c[oó]digo|descuento\w*)\b[^.!?\n]*[.!?]*", re.IGNORECASE)


def _goodbye_only(reply: str) -> str:
    """A goodbye reply without the closing questions or a promotion (Gemini
    still added "Le recordamos la promoción…" to 1 goodbye in 20, 2026-11-07)."""
    text = _CLOSING_RE.sub("", _OPTIONS_RE.sub("", reply))
    # Cut at the promotion, not just its sentence: what follows refers to it
    # ("¡No dudes en preguntar por ellas!", 2 of 3 live runs, 2026-11-09).
    promo = _PROMO_SENTENCE.search(text)
    text = text[:promo.start()] if promo else text
    text = _drop_dangling(re.sub(r"[ \t]{2,}", " ", text).strip())
    return text or _GOODBYE_FALLBACK


_NEW_CUSTOMER_PROMO = re.compile(
    r"[^.!?\n]*\b(promo\w*|c[oó]digo|2x1)\b[^.!?\n]*\b(primera compra|nuev[oa]s?|primera vez)\b[^.!?\n]*[.!?]*",
    re.IGNORECASE)


def _without_new_customer_promo(reply: str) -> str:
    """The goodbye kept selling a first-purchase-only 2x1 to whoever said "no"
    to "¿algo más?" (4 of 4 live runs, despite the prompt) — most of them are
    regulars. Other promotions stay."""
    return _drop_dangling(re.sub(r"[ \t]{2,}", " ", _NEW_CUSTOMER_PROMO.sub("", reply)).strip())


def _without_promotions(reply: str) -> str:
    return _drop_dangling(re.sub(r"\n{3,}", "\n\n", _PROMO_SENTENCE.sub("", reply)).strip())


_WEEKDAYS_ES = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]

# A WhatsApp chat lives for months. After this long without messages the
# customer starts a new conversation: fresh history (bounded tokens/memory,
# no stale "mañana" from last week) — a booking already made still reaches
# the agent through recentReservation.
_WHATSAPP_SESSION_IDLE_SECONDS = 6 * 60 * 60

# The topic tag must never delay or break the customer's reply.
_WHATSAPP_TOPIC_TIMEOUT_SECONDS = 10


async def _run_one_shot_json(runner, app_name: str, output_key: str, payload: dict) -> dict:
    """Runs a no-tools agent once on a throwaway session and parses its JSON
    output. The session is deleted afterwards — these run per WhatsApp
    message, and InMemorySessionService would otherwise keep every one."""
    # One fixed user id: InMemorySessionService keeps an (empty) dict per user
    # id even after its last session is deleted.
    user_id = app_name
    session = await _session_service.create_session(
        app_name=app_name, user_id=user_id, session_id=str(uuid.uuid4()), state={output_key: ""})
    try:
        message = Content(role="user", parts=[Part(text=json.dumps(payload, ensure_ascii=False))])
        raw = ""
        async for event in runner.run_async(user_id=user_id, session_id=session.id, new_message=message):
            if event.is_final_response() and event.content and event.content.parts:
                text = "".join(p.text or "" for p in event.content.parts if not getattr(p, "thought", False)).strip()
                if text:
                    raw = text
        try:
            result = json.loads(_strip_json_fences(raw)) if raw else {}
        except json.JSONDecodeError:
            result = {}
        return result if isinstance(result, dict) else {}
    finally:
        await _session_service.delete_session(app_name=app_name, user_id=user_id, session_id=session.id)


async def _classify_whatsapp_message(message: str, previous_reply: str | None) -> dict:
    """{"topic", "outcome"} for one customer message, each None when the
    classifier failed, timed out or answered something off the list."""
    try:
        result = await asyncio.wait_for(
            _run_one_shot_json(_whatsapp_topic_runner, "loan_agents_whatsapp_topic", "whatsapp_topic_result",
                               {"message": message, "previousReply": previous_reply or None}),
            timeout=_WHATSAPP_TOPIC_TIMEOUT_SECONDS)
    except Exception:
        logger.exception("[whatsapp_topic] classification failed")
        return {"topic": None, "outcome": None}
    topic, outcome = result.get("topic"), result.get("outcome")
    return {"topic": topic if topic in WHATSAPP_TOPICS else None,
            "outcome": outcome if outcome in WHATSAPP_OUTCOMES and outcome != "none" else None}


async def _classify_whatsapp_topic(message: str, previous_reply: str | None) -> str | None:
    return (await _classify_whatsapp_message(message, previous_reply))["topic"]


_CLIENT_STATUSES = ("found", "not_found", "ambiguous", "unavailable")
# The campaign's own words (its ads' greetings included) and Meta's default
# greeting, which an ad click often arrives as.
_CAMPAIGN_WORDS = re.compile(
    r"autoservicio|24\s*h|24 horas|de noche|locker|casiller|red gmo|qr gmo|en mi zona|mi negocio|\bsocio",
    re.IGNORECASE)
_DEFAULT_GREETING = re.compile(r"learn more about your business|m[aá]s informaci[oó]n", re.IGNORECASE)
# Things only the company agent does: a chat in the campaign goes back to it for these.
_COMPANY_WORDS = re.compile(r"reserv|\bcita\b|apart[ae]r|\bpuntos\b", re.IGNORECASE)


def _whatsapp_route(company_id: int, client_status: str, message: str, ad_referral: dict | None,
                    previous_route: str | None, first_message: bool) -> str:
    """Which agent answers this message — decided here, never by the model.
    Clients of the company always get the company agent; the campaign agent is
    only for non-clients of a company running the campaign who write about it."""
    if not runs_campaign(company_id) or client_status in ("found", "ambiguous"):
        return "company"
    if ad_referral or _CAMPAIGN_WORDS.search(message or ""):
        return "campaign"
    if first_message and _DEFAULT_GREETING.search(message or ""):
        return "campaign"
    if previous_route == "campaign" and not _COMPANY_WORDS.search(message or ""):
        return "campaign"
    return "company"


@app.post("/support/whatsapp-reservations", response_model=WhatsAppReservationsResponse)
async def support_whatsapp_reservations(req: WhatsAppReservationsRequest) -> WhatsAppReservationsResponse:
    """A business's customers chatting on WhatsApp: shows its service catalog
    and free slots, and proposes a CREATE_RESERVATION. smartloans_backend/modules/
    whatsappReservations.py books it only after the customer's "sí".

    The session is keyed by phone so the chat keeps its history. Because it
    persists, a proposal from an earlier turn stays in session.state — so
    pendingAction is read from THIS turn's events only, never from state.

    Keyed by company + branch + phone: the same customer chatting with two
    branches (two WhatsApp numbers) gets two separate conversations."""
    user_id = f"wa-reservations-{req.companyId}-{req.branchId or 0}-{req.phone}"
    existing = await _session_service.get_session(
        app_name="loan_agents_whatsapp_reservations", user_id=user_id, session_id=user_id)
    if existing is not None and time.time() - existing.last_update_time > _WHATSAPP_SESSION_IDLE_SECONDS:
        await _session_service.delete_session(
            app_name="loan_agents_whatsapp_reservations", user_id=user_id, session_id=user_id)
        _CLOSED_WHATSAPP_CHATS.discard(user_id)
        _HANDOFF_WHATSAPP_CHATS.discard(user_id)
    if _is_reaction(req.message) or (user_id in _CLOSED_WHATSAPP_CHATS
                                     and (_is_ack(req.message) or _is_closing_thanks(req.message))):
        # A reaction is never answered, and an "ok" after a goodbye doesn't reopen the chat.
        return WhatsAppReservationsResponse(reply="", conversationStage="closed")
    session = await _get_or_create_pos_session(
        app_name="loan_agents_whatsapp_reservations",
        user_id=user_id,
        session_id=user_id,
        # The session is keyed by company + branch + phone, so these never
        # change for it. get_my_reward_points and get_machine_availability read them from here — the
        # phone is Meta's verified sender, never something the model chose.
        initial_state={"whatsapp_reservations_reply": "",
                       "wa_company_id": req.companyId,
                       "wa_branch_id": req.branchId,
                       "wa_customer_phone": req.phone},
    )
    # Tagged in parallel with the reply, so it adds no latency. The previous
    # reply (still in state before this turn) lets "3" or "sí" be read in context.
    prev_reply = session.state.get("whatsapp_reservations_reply") or ""
    classify_task = asyncio.create_task(_classify_whatsapp_message(req.message, prev_reply))
    # Operational notices (POS "Avisos operativos": closed today, special hours…) go in
    # every turn's context so the model never answers from the regular schedule while
    # one applies. Fetched in parallel, capped, cached 60 s; a failure just omits them.
    notices_task = asyncio.create_task(asyncio.wait_for(
        asyncio.to_thread(fetch_active_notices, req.companyId, req.branchId), timeout=3))
    # Hermosillo is UTC-7 all year — same convention as tools/backend_api.py.
    now_local = datetime.now(timezone.utc) - timedelta(hours=7)
    context = {
        "companyId": req.companyId,
        "companyName": req.companyName,
        "branchId": req.branchId,
        "branchName": req.branchName,
        "customerName": _clean_customer_name(req.customerName),
        "today": now_local.date().isoformat(),
        "nowTime": now_local.strftime("%H:%M"),
        "nextDays": [
            {"date": d.isoformat(), "weekday": _WEEKDAYS_ES[d.weekday()]}
            for d in (now_local.date() + timedelta(days=i) for i in range(8))
        ],
        "recentReservation": req.recentReservation,
    }
    try:
        notices = context_notices(await notices_task)
    except Exception as e:  # noqa: BLE001 — timeout or backend error: answer without them
        logger.warning("[whatsapp_reservations] operational notices unavailable: %s", type(e).__name__)
        notices = []
    if notices:
        context["operationalNotices"] = notices
    if req.adReferral:
        context["adReferral"] = req.adReferral
    if req.sharedLocation:
        context["sharedLocation"] = req.sharedLocation
    if req.staffMessages:
        context["staffMessages"] = [
            {"text": str(m.get("text"))[:500], "atUtc": m.get("atUtc"),
             "kind": "notification" if m.get("kind") == "notification" else "team"}
            for m in req.staffMessages[-3:] if isinstance(m, dict) and m.get("text")]
    client = req.client if isinstance(req.client, dict) else {}
    client_status = client.get("status") if client.get("status") in _CLIENT_STATUSES else "unavailable"
    context["client"] = {"status": client_status,
                         "firstName": client.get("firstName") if client_status == "found" else None}
    route = _whatsapp_route(req.companyId, client_status, req.message, req.adReferral,
                            session.state.get("wa_route"), first_message=not session.events)
    runner = _whatsapp_campaign_runner if route == "campaign" else _whatsapp_reservations_runner
    message = Content(role="user", parts=[Part(text=f"{req.message}\n\nContext: {json.dumps(context, ensure_ascii=False)}")])

    # The reply is read from THIS turn's final events, never from
    # session.state: when Gemini ends a turn with an empty response (seen with
    # a bare "3" after the menu), output_key keeps the PREVIOUS turn's text and
    # the customer got the old message again — every answer one turn late.
    # One retry with an internal nudge recovers the empty turn.
    # Text the model writes in the same step as a tool call (e.g. a goodbye
    # before get_promotions) is not a "final response" event, so the reply is
    # every model text of this turn, joined — not just the last one.
    pending_raw = None
    reply = ""
    failed_tools = set()  # read tools that answered "unavailable" (tools/safe_tool.py) and weren't retried OK
    for attempt in range(2):
        texts = []
        async for event in runner.run_async(user_id=user_id, session_id=session.id, new_message=message,
                                            state_delta={"wa_route": route, "wa_client_status": client_status}):
            delta = event.actions.state_delta if event.actions else {}
            if "pending_action" in delta:
                pending_raw = delta["pending_action"]
            for call in (p.function_response for p in ((event.content and event.content.parts) or [])
                         if p.function_response):
                if isinstance(call.response, dict) and call.response.get("status") == "unavailable" and "error" in call.response:
                    failed_tools.add(call.name)
                else:
                    failed_tools.discard(call.name)
            if not event.partial and event.content and event.content.role == "model" and event.content.parts:
                text = "".join(p.text or "" for p in event.content.parts if not getattr(p, "thought", False)).strip()
                if text:
                    texts.append(text)
        reply = "\n\n".join(texts)
        if reply:
            break
        message = Content(role="user", parts=[Part(text=(
            "(Mensaje interno del sistema, no del cliente: tu respuesta anterior quedó vacía. "
            "Responde ahora al último mensaje del cliente siguiendo tus instrucciones.)"))])

    pending_action = PendingAction(**pending_raw) if isinstance(pending_raw, dict) else None
    classified = await classify_task  # started with the turn; long done by now
    if reply and failed_tools:
        # Nothing was answered: no "¿Te funcionó?" (the customer said "No" to
        # one after a timeout, 2026-11-02), and the dashboard counts it as a failure.
        logger.warning("[whatsapp_reservations] tools unavailable this turn: %s", sorted(failed_tools))
        reply = _CLOSING_RE.sub("", _OPTIONS_RE.sub("", reply)).strip()
        if "?" not in reply and "de nuevo" not in reply.lower():
            reply += "\n\nEscríbeme de nuevo en un momento y lo reviso."
        stage, feedback = "error", None
    elif reply:
        handoff = isinstance(pending_raw, dict) and pending_raw.get("capability") == "REQUEST_HUMAN"
        if (not handoff and not pending_raw and user_id not in _HANDOFF_WHATSAPP_CHATS
                and _promises_a_person(reply)):
            logger.warning("[whatsapp_reservations] reply promised a person without REQUEST_HUMAN: handing off")
            pending_raw = {"capability": "REQUEST_HUMAN", "fields": {"reason": f"El cliente escribió: {req.message[:150]}"},
                           "confirmationSummary": "Atención de una persona"}
            handoff = True
            pending_action = PendingAction(**pending_raw)
        if handoff:
            _HANDOFF_WHATSAPP_CHATS.add(user_id)
        if user_id in _HANDOFF_WHATSAPP_CHATS:
            # Waiting for a person: no "¿Hay algo más…?" / "¿Te funcionó?" in any wording.
            reply = _drop_dangling(_ANY_MORE_QUESTION.sub("", _CLOSING_RE.sub("", _OPTIONS_RE.sub("", reply))).strip()) or reply
        if user_id in _HANDOFF_WHATSAPP_CHATS and "promo" not in req.message.lower():
            reply = _without_promotions(reply) or _GOODBYE_FALLBACK
        if _MORE_QUESTION in prev_reply.lower() and _answer_kind(req.message) == "no":
            reply = _without_new_customer_promo(reply) or _GOODBYE_FALLBACK
        answers_feedback = _FEEDBACK_QUESTION in prev_reply.lower() and bool(_answer_kind(req.message))
        if (_closes_chat(prev_reply, req.message) or classified["outcome"] == "implicit_positive") \
                and not answers_feedback and not pending_raw and "promo" not in req.message.lower():
            # A goodbye — or "en un rato paso" — never asks "¿Te funcionó?" /
            # "¿algo más?" back, nor sells (a first-purchase 2x1 to a returning
            # customer, 1 of 3 live runs, 2026-11-09).
            reply = _goodbye_only(reply)
        if not (_FEEDBACK_QUESTION in prev_reply.lower() and _answer_kind(req.message) == "yes"):
            # "¿Hay algo más…?" only follows a "sí" to "¿Te funcionó?": Gemini
            # added it to 5 of 12 plain answers (2026-11-09).
            reply = _drop_dangling(_ANY_MORE_QUESTION.sub("", reply).strip()) or reply
        reply = _fix_closing_options(reply)
        stage, feedback = _conversation_stage(prev_reply, req.message, reply,
                                              pending_action.capability if pending_action else None)
    else:
        reply = "Perdón, se me complicó responderte. ¿Me lo puedes escribir de otra forma?"
        stage, feedback = "error", None
    outcome = None if stage == "error" else _message_outcome(
        prev_reply, req.message, pending_action.capability if pending_action else None, classified["outcome"])
    if stage == "open" and outcome in ("explicit_positive", "implicit_positive") and "?" not in reply:
        stage = "closed"  # "en un rato paso" → "¡Te esperamos!": done, nothing left to ask
    if stage == "open" and "?" not in reply and (
            (route == "campaign" and _has_thanks(req.message))
            or (_is_ack(req.message) and any(m.get("kind") == "notification" for m in context.get("staffMessages") or []))):
        # Campaign thanks after the flow, or "Ok" to a receipt: one short line and
        # done. Rosa's chat went on for 4 thanks-and-replies (2026-11-13).
        stage = "closed"
    if stage == "closed":
        _CLOSED_WHATSAPP_CHATS.add(user_id)
    else:
        _CLOSED_WHATSAPP_CHATS.discard(user_id)
    return WhatsAppReservationsResponse(reply=reply, pendingAction=pending_action, topic=classified["topic"],
                                        conversationStage=stage, feedback=feedback, outcome=outcome,
                                        route=route)


class WhatsAppInsightsTopicCount(BaseModel):
    topic: str
    count: int


class WhatsAppInsightsRequest(BaseModel):
    companyId: int
    startDate: str
    endDate: str
    topicCounts: list[WhatsAppInsightsTopicCount] = []
    # Customer messages of the period, newest first, phones/emails already
    # stripped by smartloans_backend (modules/whatsappChatMessages).
    messages: list[str]


class WhatsAppCommonDoubt(BaseModel):
    question: str
    count: int = 0
    suggestion: str = ""


class WhatsAppInsightsResponse(BaseModel):
    summary: str = ""
    commonDoubts: list[WhatsAppCommonDoubt] = []
    unmetNeeds: list[str] = []
    messagesAnalyzed: int = 0


# Bounds the prompt: enough to see patterns, far below the model's context.
_WHATSAPP_INSIGHTS_MAX_MESSAGES = 500
_WHATSAPP_INSIGHTS_MAX_CHARS = 300


@app.post("/support/whatsapp-insights", response_model=WhatsAppInsightsResponse)
async def support_whatsapp_insights(req: WhatsAppInsightsRequest) -> WhatsAppInsightsResponse:
    """POS "¿Qué quieren mis clientes?": summarizes a period of WhatsApp
    customer messages for one company — common doubts with a suggested
    action, and needs the business doesn't cover. Advisory, read-only; the
    backend never stores it or sends it to customers."""
    messages = [m.strip()[:_WHATSAPP_INSIGHTS_MAX_CHARS] for m in req.messages if m and m.strip()]
    messages = messages[:_WHATSAPP_INSIGHTS_MAX_MESSAGES]
    if not messages:
        return WhatsAppInsightsResponse(summary="Todavía no hay mensajes de clientes en este periodo.")
    result = await _run_one_shot_json(
        _whatsapp_insights_runner, "loan_agents_whatsapp_insights", "whatsapp_insights_result",
        {"period": {"startDate": req.startDate, "endDate": req.endDate},
         "topicCounts": [t.model_dump() for t in req.topicCounts],
         "messages": messages})
    doubts = [
        WhatsAppCommonDoubt(question=str(d.get("question", "")), count=int(d.get("count") or 0),
                            suggestion=str(d.get("suggestion", "")))
        for d in result.get("commonDoubts", []) if isinstance(d, dict) and d.get("question")
    ][:5]
    return WhatsAppInsightsResponse(
        summary=str(result.get("summary", "")),
        commonDoubts=doubts,
        unmetNeeds=[str(n) for n in result.get("unmetNeeds", []) if n][:10],
        messagesAnalyzed=len(messages),
    )


# --------------------------------------------------
# Signup "Asistente GMO" — which service is the visitor here for?
# --------------------------------------------------
# Public: the signup page calls it from the browser before any account exists,
# so there's no companyId (not billed) — bounded by input limits, a per-IP
# hourly limit and a timeout instead. Stateless: the page sends the short
# conversation each time. Read-only, never writes.
_FINDER_MAX_TURNS = 8          # conversation items kept (visitor + assistant)
_FINDER_MAX_CHARS = 500
_FINDER_MAX_QUESTIONS = 2      # clarifying questions before it must decide
_FINDER_TIMEOUT_SECONDS = 20
_FINDER_RATE_LIMIT_PER_HOUR = int(os.getenv("SERVICE_FINDER_RATE_LIMIT_PER_HOUR", "30"))
_finder_calls: dict[str, deque] = defaultdict(deque)


class ServiceFinderTurn(BaseModel):
    role: Literal["assistant", "visitor"]
    text: str


class ServiceFinderRequest(BaseModel):
    conversation: list[ServiceFinderTurn]


class ServiceFinderResponse(BaseModel):
    status: Literal["recommend", "ask", "unsure"]
    reply: str
    service: str | None = None
    alternatives: list[str] = []
    options: list[str] = []


def _signup_rate_limit(request: Request, calls: dict[str, deque], per_hour: int) -> None:
    """Per-IP hourly limit for the public signup endpoints (no account yet, so no company to bill)."""
    forwarded = request.headers.get("x-forwarded-for", "")
    ip = forwarded.split(",")[0].strip().split(":")[0] if forwarded else (request.client.host if request.client else "unknown")
    now = time.monotonic()
    window = calls[ip]
    while window and now - window[0] > 3600:
        window.popleft()
    if len(window) >= per_hour:
        raise HTTPException(status_code=429, detail="Demasiadas consultas. Intenta más tarde.")
    window.append(now)


def _finder_response(result: dict, questions_left: int) -> ServiceFinderResponse:
    """Keeps only what the page can act on: known service ids, a bounded
    question with tappable options, and no question once the budget is spent."""
    reply = str(result.get("reply") or "").strip()[:400]
    status = result.get("status")
    service = result.get("service")
    if status == "recommend" and service in FINDER_SERVICE_IDS:
        alternatives = [a for a in result.get("alternatives") or [] if a in FINDER_SERVICE_IDS and a != service][:2]
        return ServiceFinderResponse(status="recommend", service=service, alternatives=alternatives, reply=reply)
    options = [str(o).strip()[:60] for o in result.get("options") or [] if str(o).strip()][:4]
    if status == "ask" and questions_left > 0 and reply and len(options) >= 2:
        return ServiceFinderResponse(status="ask", reply=reply, options=options)
    return ServiceFinderResponse(
        status="unsure",
        reply=reply if status == "unsure" and reply else "No estoy seguro de cuál te conviene. Elige el servicio que buscas:")


@app.post("/signup/service-finder", response_model=ServiceFinderResponse)
async def signup_service_finder(req: ServiceFinderRequest, request: Request) -> ServiceFinderResponse:
    turns = [{"role": t.role, "text": t.text.strip()[:_FINDER_MAX_CHARS]}
             for t in req.conversation if t.text and t.text.strip()][-_FINDER_MAX_TURNS:]
    if not turns or turns[-1]["role"] != "visitor":
        raise HTTPException(status_code=400, detail="Escribe qué buscas.")
    questions_left = max(0, _FINDER_MAX_QUESTIONS - sum(1 for t in turns if t["role"] == "assistant"))
    _signup_rate_limit(request, _finder_calls, _FINDER_RATE_LIMIT_PER_HOUR)
    try:
        result = await asyncio.wait_for(
            _run_one_shot_json(_service_finder_runner, "loan_agents_service_finder", "service_finder_result",
                               {"services": list(FINDER_SERVICES), "conversation": turns,
                                "questionsLeft": questions_left}),
            timeout=_FINDER_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        raise HTTPException(status_code=504, detail="El asistente tardó demasiado. Intenta de nuevo.")
    except Exception:
        logger.exception("[service_finder] run failed")
        raise HTTPException(status_code=502, detail="El asistente no está disponible. Elige tu servicio abajo.")
    response = _finder_response(result, questions_left)
    logger.info("[service_finder] turns=%d status=%s service=%s", len(turns), response.status, response.service)
    return response


# --------------------------------------------------
# POS signup — "Sube tu menú o catálogo": what does this new business sell?
# --------------------------------------------------
# Public (called from the signup wizard before the account is finished), so
# bounded like the service finder: size/type limits, per-IP hourly limit,
# timeout. Read-only: returns a summary, a draft item list and suggested POS
# modules; storing or importing anything is the frontend/backend's job.
_MENU_TIMEOUT_SECONDS = 60
_MENU_RATE_LIMIT_PER_HOUR = int(os.getenv("BUSINESS_MENU_RATE_LIMIT_PER_HOUR", "15"))
_MENU_MAX_ITEMS = 60
_menu_calls: dict[str, deque] = defaultdict(deque)


class BusinessMenuRequest(BaseModel):
    businessName: str | None = None
    url: str | None = None
    fileBase64: str | None = None
    mimeType: str | None = None
    fileName: str | None = None


class BusinessMenuItem(BaseModel):
    name: str
    price: float | None = None


class BusinessMenuCategory(BaseModel):
    name: str
    items: list[BusinessMenuItem] = []


class BusinessMenuResponse(BaseModel):
    readable: bool
    businessType: str = ""
    summary: str = ""
    categories: list[BusinessMenuCategory] = []
    itemCount: int = 0
    suggestedModules: list[str] = []
    questions: list[str] = []


async def _run_one_shot_parts(runner, app_name: str, output_key: str, parts: list) -> dict:
    """Like _run_one_shot_json, for multimodal input (a document/image Part
    next to the JSON context)."""
    user_id = app_name
    session = await _session_service.create_session(
        app_name=app_name, user_id=user_id, session_id=str(uuid.uuid4()), state={output_key: ""})
    try:
        raw = ""
        async for event in runner.run_async(user_id=user_id, session_id=session.id,
                                            new_message=Content(role="user", parts=parts)):
            if event.is_final_response() and event.content and event.content.parts:
                text = "".join(p.text or "" for p in event.content.parts if not getattr(p, "thought", False)).strip()
                if text:
                    raw = text
        try:
            result = json.loads(_strip_json_fences(raw)) if raw else {}
        except json.JSONDecodeError:
            result = {}
        return result if isinstance(result, dict) else {}
    finally:
        await _session_service.delete_session(app_name=app_name, user_id=user_id, session_id=session.id)


def _business_menu_response(result: dict) -> BusinessMenuResponse:
    """Keeps known module ids, bounded text and at most _MENU_MAX_ITEMS items."""
    categories: list[BusinessMenuCategory] = []
    budget = _MENU_MAX_ITEMS
    for c in result.get("categories") or []:
        if not isinstance(c, dict) or budget <= 0:
            continue
        items = []
        for it in c.get("items") or []:
            if budget <= 0 or not isinstance(it, dict) or not str(it.get("name") or "").strip():
                continue
            price = it.get("price")
            try:
                price = round(float(price), 2) if price is not None and float(price) >= 0 else None
            except (TypeError, ValueError):
                price = None
            items.append(BusinessMenuItem(name=str(it["name"]).strip()[:120], price=price))
            budget -= 1
        if items:
            categories.append(BusinessMenuCategory(name=str(c.get("name") or "General").strip()[:80], items=items))
    readable = bool(result.get("readable", bool(categories)))
    return BusinessMenuResponse(
        readable=readable,
        businessType=str(result.get("businessType") or "").strip()[:80],
        summary=str(result.get("summary") or "").strip()[:500],
        categories=categories if readable else [],
        itemCount=sum(len(c.items) for c in categories) if readable else 0,
        suggestedModules=[m for m in dict.fromkeys(result.get("suggestedModules") or []) if m in MENU_MODULE_IDS] if readable else [],
        questions=[str(q).strip()[:200] for q in (result.get("questions") or []) if str(q).strip()][:3] if readable else [],
    )


@app.post("/signup/business-menu", response_model=BusinessMenuResponse)
async def signup_business_menu(req: BusinessMenuRequest, request: Request) -> BusinessMenuResponse:
    url = (req.url or "").strip()
    if not req.fileBase64 and not url:
        raise HTTPException(status_code=400, detail="Sube un archivo o escribe la dirección de tu página.")
    material: list[Part]
    source: str
    if req.fileBase64:
        if len(req.fileBase64) > MENU_MAX_FILE_BYTES * 4 // 3 + 4:
            raise HTTPException(status_code=413, detail="El archivo es muy grande (máximo 8 MB).")
        try:
            data = base64.b64decode(req.fileBase64, validate=True)
        except (ValueError, base64.binascii.Error):
            raise HTTPException(status_code=400, detail="No pude leer el archivo. Intenta subirlo de nuevo.")
        try:
            material = menu_file_to_parts(data, req.mimeType or "", req.fileName or "")
        except MenuFileError as exc:
            raise HTTPException(status_code=415, detail=str(exc))
        source = "file"
    else:
        if not url.lower().startswith(("http://", "https://")):
            url = f"https://{url}"
        _signup_rate_limit(request, _menu_calls, _MENU_RATE_LIMIT_PER_HOUR)
        try:
            page = await asyncio.wait_for(asyncio.to_thread(fetch_website, url), timeout=15)
        except (WebsiteError, asyncio.TimeoutError):
            raise HTTPException(status_code=422, detail="No pude abrir esa página. Revisa la dirección o sube un archivo.")
        text = "\n".join(x for x in (page.get("title"), page.get("description"), page.get("text")) if x)
        if not text.strip():
            raise HTTPException(status_code=422, detail="Esa página no tiene texto que pueda leer. Sube tu menú como archivo.")
        material = [Part(text=f"Página: {page.get('url')}\n\n{text}")]
        source = "url"
    if source == "file":
        _signup_rate_limit(request, _menu_calls, _MENU_RATE_LIMIT_PER_HOUR)

    context = {"businessName": (req.businessName or "").strip()[:100] or None,
               "modules": list(MENU_POS_MODULES), "source": source}
    try:
        result = await asyncio.wait_for(
            _run_one_shot_parts(_business_menu_runner, "loan_agents_business_menu", "business_menu_result",
                                [Part(text=json.dumps(context, ensure_ascii=False)), *material]),
            timeout=_MENU_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        raise HTTPException(status_code=504, detail="El análisis tardó demasiado. Intenta con un archivo más pequeño.")
    except Exception:
        logger.exception("[business_menu] run failed")
        raise HTTPException(status_code=502, detail="No pude analizar tu menú ahorita. Puedes continuar sin él.")
    response = _business_menu_response(result)
    logger.info("[business_menu] source=%s readable=%s items=%d modules=%s",
                source, response.readable, response.itemCount, response.suggestedModules)
    return response


class OrderStaleEntry(BaseModel):
    orderId: int
    status: str
    ageMinutes: int


class OrderTriageResponse(BaseModel):
    summary: str = ""
    staleOrders: list[OrderStaleEntry] = []


@app.post("/orders/triage-summary", response_model=OrderTriageResponse)
async def orders_triage_summary() -> OrderTriageResponse:
    """Read-only summary of today's orders, flagging any stuck too long in a
    non-terminal status. Never changes an order's status itself."""
    user_id = f"ordertriage-{uuid.uuid4()}"
    session = await _session_service.create_session(
        app_name="loan_agents_order_triage",
        user_id=user_id,
        session_id=str(uuid.uuid4()),
        state={"order_triage_result": "{}"},
    )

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


@app.get("/health")
async def health() -> dict:
    return {"status": "ok"}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=PORT)
