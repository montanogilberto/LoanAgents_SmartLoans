"""
Shared helper for POS support agents that need to PROPOSE a write action,
not just explain. Each /support/pos-* call reuses the SAME ADK session for
a given (topic, conversationId) — see modules/agent_runtime.py's _get_or_create_pos_session
— so the agent DOES see prior turns of this conversation and can gather
required fields across several messages before proposing (e.g. ask for the
product, then the payment method, then propose). Only a server restart
(in-memory session store) or a "clear history"/new-conversation action
resets this.

The tool writes the proposal into ToolContext.state, NOT anywhere durable.
The route reads it from THIS turn's events (the tool event's state_delta —
modules/pos_support.py, modules/whatsapp_conversation.py), never from
session.state, which still holds earlier turns' proposals, and returns it to
the backend as `pendingAction`. The backend
(smartloans_backend/modules/posSupportChat.py) is what actually persists
it (in-process, with a TTL) and is the ONLY place that ever executes the
real write — this tool never calls the backend itself.

Before writing the proposal, `fields` is checked against
retrieval/contracts.py's CONTRACTS for this capability — the
machine-readable version of the required-field rules each agent's prompt
states in prose. This exists because an LLM occasionally drifts from its
own prompt (a missing digit, a made-up clientType); catching that here
surfaces it to the cashier in the SAME turn instead of one round-trip
later, after they've already confirmed, as a backend error.
"""
from __future__ import annotations

import functools
import logging
from collections.abc import Callable, Collection

from google.adk.tools import ToolContext

from retrieval.contracts import CONTRACTS
from tools.operational_notices import blocking_notice, fetch_active_notices
from tools.safe_tool import run_bounded

logger = logging.getLogger(__name__)


def propose_action(capability: str, fields: dict, confirmation_summary: str, tool_context: ToolContext) -> dict:
    """Records a proposed write action for this turn. Call this ONLY when
    you have every required field from the user's message — never propose
    with a guessed or missing value.

    Args:
        capability: The exact capability name being proposed, e.g. "CREATE_CLIENT".
        fields: The validated fields to use if confirmed.
        confirmation_summary: A short, human-readable summary to show the
            user, asking them to confirm (you should relay this back to
            them as your reply).

    Returns:
        {"proposed": true} on success.
        {"proposed": false, "errors": [...]} if `fields` fails the
        capability's contract (retrieval/contracts.py) — when this happens,
        do NOT tell the user it was proposed; ask them for a corrected value
        for whichever field the error names, then call this tool again.
    """
    errors = _contract_errors(capability, fields)
    if not errors and _needs_notices(capability, tool_context):
        errors = _notice_errors(fields, fetch_active_notices(*_channel(tool_context)))
    return _record(capability, fields, confirmation_summary, errors, tool_context)


def make_propose_action(allowed_for: Callable[[int | None], Collection[str]]):
    """propose_action for one chat agent: refuses, before the model is told it worked, any
    capability not in allowed_for(company_id). The company comes from the channel, never from
    the model. Without this the agent could "propose" something the backend ignores, and tell
    the customer it was done."""
    @functools.wraps(propose_action)   # ADK declares it to the model exactly like propose_action
    async def gated(capability, fields, confirmation_summary, tool_context):
        company_id, _ = _channel(tool_context)
        if capability not in allowed_for(company_id):
            logger.warning("[propose_action] refused | company=%s capability=%s", company_id,
                           capability if capability in CONTRACTS else "unknown")
            return {"proposed": False, "errors": [
                "Esa acción no está disponible en este chat: no se hizo ni se va a hacer. "
                "No le digas al cliente que quedó registrada."]}
        errors = _contract_errors(capability, fields)
        if not errors and _needs_notices(capability, tool_context):
            try:
                notices = await run_bounded(fetch_active_notices, *_channel(tool_context))
            except TimeoutError:
                notices = None   # fails open, like any other failure to read them
            errors = _notice_errors(fields, notices)
        # Checked last, with no await before recording: two calls of one step run at the same time.
        errors = errors or _second_action_errors(capability, tool_context)
        if not errors:
            tool_context.state["pending_action_turn"] = getattr(tool_context, "invocation_id", None)
        return _record(capability, fields, confirmation_summary, errors, tool_context)
    return gated


def _second_action_errors(capability: str, tool_context) -> list[str]:
    """The backend takes one action per turn, and the last one silently replaced the others.
    The same action again is a correction, and asking for a person always wins: losing a handoff
    is worse. state["pending_action"] also holds earlier turns' proposals, hence the turn id."""
    turn = getattr(tool_context, "invocation_id", None)
    first = (tool_context.state.get("pending_action") or {}).get("capability")
    if turn is None or tool_context.state.get("pending_action_turn") != turn or capability in (first, "REQUEST_HUMAN"):
        return []
    return [f"En este mensaje ya se hizo {first} y solo puede ir una acción por mensaje: esta NO se hizo. "
            "Contesta lo primero y dile al cliente que lo otro lo ven en su siguiente mensaje."]


def _channel(tool_context) -> tuple:
    return tool_context.state.get("wa_company_id"), tool_context.state.get("wa_branch_id")


def _contract_errors(capability: str, fields: dict) -> list[str]:
    contract = CONTRACTS.get(capability)
    return contract.validate(fields) if contract is not None else []


def _needs_notices(capability: str, tool_context) -> bool:
    return capability == "CREATE_RESERVATION" and bool(tool_context.state.get("wa_company_id"))


def _notice_errors(fields: dict, notices: list[dict] | None) -> list[str]:
    """An operational notice (e.g. closed today for lack of water) forbids booking that day —
    enforced here, not only in the prompt. Unknown notices (backend down) fail open: the
    regular schedule still applies."""
    blocked = blocking_notice(notices, str(fields.get("reservationDate") or ""), str(fields.get("timeSlot") or "") or None)
    return [] if not blocked else [
        "No se puede reservar en esa fecha/hora por un aviso del negocio: "
        f"{blocked.get('customerMessage')} Ofrece otro día que no esté afectado."]


def _record(capability: str, fields: dict, confirmation_summary: str, errors: list[str], tool_context) -> dict:
    if errors:
        return {"proposed": False, "errors": errors}
    tool_context.state["pending_action"] = {
        "capability": capability,
        "fields": fields,
        "confirmationSummary": confirmation_summary,
    }
    return {"proposed": True}
