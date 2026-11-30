"""
Agent runtime: the ONE session service every endpoint shares, the
MeteredRunner for each agent (app_names unchanged — they key sessions and
billing), and the session / one-shot run helpers.
"""
import json
import uuid
from contextlib import asynccontextmanager

from google.adk.sessions import InMemorySessionService
from google.genai.types import Content, Part

from agents import (
    orchestrator_agent, contract_agent, id_document_agent, face_validation_agent,
    analysis_agent, evidence_validation_agent, transfer_extraction_agent, cash_register_agent, expense_agent,
    ticket_extraction_agent, client_followup_agent, order_triage_agent, pos_clients_support_agent,
    pos_income_support_agent, pos_expenses_support_agent, pos_accounting_support_agent,
    pos_rewards_support_agent, whatsapp_reservations_agent, product_extraction_agent,
    product_web_lookup_agent, whatsapp_topic_agent, whatsapp_insights_agent, whatsapp_campaign_agent,
    service_finder_agent, business_menu_agent,
)
from agents.support import support_agent
from metering import MeteredRunner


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


@asynccontextmanager
async def _one_turn_session(*, app_name: str, user_id: str, state: dict | None = None, session_id: str | None = None):
    """A session for exactly one agent run, deleted when the block ends (even on error).

    Per-request sessions used to stay in InMemorySessionService for the life of the
    process with all their events — the user message's inline INE photos, face photos and
    presence video included (2026-11-30). Read results with get_session INSIDE the block:
    it returns a copy, so the copy stays usable after the session is gone."""
    session = await _session_service.create_session(
        app_name=app_name, user_id=user_id, session_id=session_id, state=state)
    try:
        yield session
    finally:
        await _session_service.delete_session(app_name=app_name, user_id=user_id, session_id=session.id)
        # InMemorySessionService keeps an empty dict per user id after its last session is
        # deleted, and these user ids are mostly unique per request: drop it too.
        users = _session_service.sessions.get(app_name, {})
        if user_id in users and not users[user_id]:
            del users[user_id]


async def _run_agent_once(runner, *, app_name: str, user_id: str, message: Content, state: dict,
                          session_id: str | None = None) -> dict:
    """Runs the agent once on a throwaway session and returns that session's final state.

    The session is fresh, so its state holds only this run's output_key values, or the
    seeded `state` defaults when the model wrote nothing. Persistent chats (POS support,
    WhatsApp) must not use this: their state still carries earlier turns."""
    async with _one_turn_session(app_name=app_name, user_id=user_id, state=state,
                                 session_id=session_id or str(uuid.uuid4())) as session:
        async for _event in runner.run_async(user_id=user_id, session_id=session.id, new_message=message):
            pass
        updated = await _session_service.get_session(app_name=app_name, user_id=user_id, session_id=session.id)
    return updated.state


def _json_output(state: dict, key: str) -> tuple[object, object]:
    """(raw, parsed) for a JSON output_key. raw is what the model left (a str, or already a
    dict with output_schema); parsed is that through json.loads after stripping ``` fences,
    {} when it isn't JSON. Callers still check the type where they need a dict."""
    raw = state.get(key, "{}")
    try:
        return raw, (json.loads(_strip_json_fences(raw)) if isinstance(raw, str) else raw)
    except json.JSONDecodeError:
        return raw, {}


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
