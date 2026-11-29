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
from datetime import datetime, timedelta, timezone
from typing import Literal

from collections import defaultdict, deque

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from google.genai.types import Content, Part

from agents.whatsapp_campaign.prompt import runs_campaign
from agents.whatsapp_topic.prompt import OUTCOMES as WHATSAPP_OUTCOMES, TOPICS as WHATSAPP_TOPICS
from agents.service_finder.catalog import SERVICES as FINDER_SERVICES, SERVICE_IDS as FINDER_SERVICE_IDS
from agents.business_menu.catalog import POS_MODULES as MENU_POS_MODULES, MODULE_IDS as MENU_MODULE_IDS
from agents.business_menu.extract import MAX_FILE_BYTES as MENU_MAX_FILE_BYTES, MenuFileError, file_to_parts as menu_file_to_parts
from agents.business_intake.website import WebsiteError, fetch_website
from modules.agent_runtime import (
    _session_service, _get_or_create_pos_session, _run_one_shot_json, _run_one_shot_parts,
    _pos_clients_support_runner, _pos_income_support_runner, _pos_expenses_support_runner,
    _pos_accounting_support_runner, _pos_rewards_support_runner, _whatsapp_reservations_runner,
    _whatsapp_campaign_runner, _whatsapp_topic_runner, _business_menu_runner,
    _service_finder_runner, _whatsapp_insights_runner,
)
from schemas.common import PendingAction
from config.settings import PORT
from intake_api import router as intake_router
from site_commercial.routes import router as site_router
from voice.twilio_bridge import router as voice_router
from voice.collections_bridge import router as collections_voice_router
from voice.aval_bridge import router as aval_voice_router
from collections_api import router as collections_router
from proof_documents_api import router as proof_documents_router
from smart_score_api import router as smart_score_router
from metering import metering_middleware
from tools.operational_notices import context_notices, fetch_active_notices
from routes_ import identity, loans, pos_catalog, pos_operations, transfers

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
# Endpoints moved out of this file (docs/main-refactor-blueprint.md), in their original order.
app.include_router(loans.router)
app.include_router(identity.router)
app.include_router(transfers.router)
app.include_router(pos_operations.router)
app.include_router(pos_catalog.router)


class PosClientsSupportRequest(BaseModel):
    conversationId: int
    companyId: int
    message: str
    clientId: int | None = None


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


@app.get("/health")
async def health() -> dict:
    return {"status": "ok"}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=PORT)
