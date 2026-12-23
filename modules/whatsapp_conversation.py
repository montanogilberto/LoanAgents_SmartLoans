"""One WhatsApp turn for a business's customer: session per company + branch + phone (idle-expired),
company or campaign agent, reply cleanup, stage/outcome for the dashboard. Holds the in-process
closed / handed-off chat sets."""

import asyncio
import json
import logging
import time
from datetime import datetime, timedelta, timezone

from google.adk.agents.invocation_context import LlmCallsLimitExceededError
from google.adk.agents.run_config import RunConfig
from google.genai.errors import APIError
from google.genai.types import Content, Part

from modules.agent_runtime import (
    _get_or_create_pos_session, _session_service, _whatsapp_campaign_runner, _whatsapp_reservations_runner,
)
from modules.whatsapp_classifier import _classify_whatsapp_message
from modules import whatsapp_trace
from modules.sessions import _one_at_a_time, _restore_session
from modules.whatsapp_rules import (
    _answer_kind, _ANY_MORE_QUESTION, _clean_customer_name, _closes_chat, _CLOSING_RE, _conversation_stage,
    _drop_dangling, _FEEDBACK_QUESTION, _fix_closing_options, _GOODBYE_FALLBACK, _goodbye_only, _has_thanks,
    _is_ack, _is_closing_thanks, _is_reaction, _message_outcome, _MORE_QUESTION, _OPTIONS_RE,
    _promises_a_person, _whatsapp_route, _without_new_customer_promo, _without_promotions,
)
from schemas.common import PendingAction
from schemas.whatsapp import WhatsAppReservationsRequest, WhatsAppReservationsResponse
from tools.model_errors import MODEL_CALL_LIMIT, TURN_TIMEOUT, model_error_code, TurnAborted
from tools.operational_notices import context_notices, fetch_active_notices

# Same logger name as before the split, so Azure log lines and searches don't change.
logger = logging.getLogger("main")


# Chats whose last reply was a goodbye: a later bare "ok" gets no answer at all
# (the backend sends nothing for an empty reply). In process, like the sessions.
_CLOSED_WHATSAPP_CHATS: set[str] = set()


# Chats handed to a person (a complaint, a closed branch): no promotions in them
# unless the customer asks — 3 of 5 live goodbyes still sold the 2x1 to a
# customer standing outside a closed branch, despite the prompt (2026-11-07).
_HANDOFF_WHATSAPP_CHATS: set[str] = set()


_WEEKDAYS_ES = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]


# A WhatsApp chat lives for months. After this long without messages the
# customer starts a new conversation: fresh history (bounded tokens/memory,
# no stale "mañana" from last week) — a booking already made still reaches
# the agent through recentReservation.
_WHATSAPP_SESSION_IDLE_SECONDS = 6 * 60 * 60


# The backend gives up at 30 s. Stopping before it means a controlled answer and a chat that
# doesn't remember a reply nobody received. Includes the wait for this customer's previous message.
_TURN_SECONDS = 25.0
_MAX_MODEL_CALLS = 8       # per turn, the retry of an empty reply included
_EMPTY_RETRY_SECONDS = 5.0  # with less than this left, the retry wouldn't finish


_CLIENT_STATUSES = ("found", "not_found", "ambiguous", "unavailable")


async def support_whatsapp_reservations(req: WhatsAppReservationsRequest) -> WhatsAppReservationsResponse:
    """One turn, plus its trace line (modules/whatsapp_trace.py) — also when it fails."""
    user_id = f"wa-reservations-{req.companyId}-{req.branchId or 0}-{req.phone}"
    trace = whatsapp_trace.TurnTrace(req.companyId, req.branchId, user_id)
    whatsapp_trace.current.set(trace)
    response = None
    try:
        async with asyncio.timeout(_TURN_SECONDS) as limit:
            async with _one_at_a_time(user_id):
                trace.started()
                response = await _turn(req, user_id, trace)
        response.turnId = trace.turn_id
        return response
    except TimeoutError as e:
        trace.error = TURN_TIMEOUT if limit.expired() else type(e).__name__
        if limit.expired():
            raise TurnAborted(TURN_TIMEOUT) from None
        raise
    except TurnAborted as e:
        trace.error = e.code
        raise
    except APIError as e:
        trace.error = model_error_code(e)
        raise
    except Exception as e:
        trace.error = type(e).__name__
        raise
    finally:
        trace.log(response)


async def _turn(req: WhatsAppReservationsRequest, user_id: str,
                trace: whatsapp_trace.TurnTrace) -> WhatsAppReservationsResponse:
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
    trace.agent(runner, route)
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
    run_started = time.monotonic()
    model_calls = 0
    try:
        for attempt in range(2):
            texts = []
            async for event in runner.run_async(user_id=user_id, session_id=session.id, new_message=message,
                                                state_delta={"wa_route": route, "wa_client_status": client_status},
                                                run_config=RunConfig(max_llm_calls=_MAX_MODEL_CALLS - model_calls)):
                trace.event(event)
                model_calls += bool(getattr(event, "usage_metadata", None))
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
            if reply or model_calls >= _MAX_MODEL_CALLS or trace.seconds() > _TURN_SECONDS - _EMPTY_RETRY_SECONDS:
                break
            message = Content(role="user", parts=[Part(text=(
                "(Mensaje interno del sistema, no del cliente: tu respuesta anterior quedó vacía. "
                "Responde ahora al último mensaje del cliente siguiendo tus instrucciones.)"))])
        run_seconds = time.monotonic() - run_started
        classified = await classify_task  # started with the turn; long done by now
    except (asyncio.CancelledError, LlmCallsLimitExceededError) as e:
        # One of our limits stopped the turn. `session` is the copy read before it.
        await _restore_session(session)
        if isinstance(e, LlmCallsLimitExceededError):
            raise TurnAborted(MODEL_CALL_LIMIT) from None
        raise

    trace.model_done(run_seconds)
    trace.raw_reply = reply
    if attempt:
        trace.repairs.append("empty_reply_retry")
    pending_action = PendingAction(**pending_raw) if isinstance(pending_raw, dict) else None
    if reply and failed_tools:
        # Nothing was answered: no "¿Te funcionó?" (the customer said "No" to
        # one after a timeout, 2026-11-02), and the dashboard counts it as a failure.
        logger.warning("[whatsapp_reservations] tools unavailable this turn: %s", sorted(failed_tools))
        trace.error = "tool_unavailable"
        reply = trace.repair("closing_after_tool_failure", reply,
                             _CLOSING_RE.sub("", _OPTIONS_RE.sub("", reply)).strip())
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
            trace.repairs.append("forced_handoff")
            pending_action = PendingAction(**pending_raw)
        if handoff:
            _HANDOFF_WHATSAPP_CHATS.add(user_id)
        if user_id in _HANDOFF_WHATSAPP_CHATS:
            # Waiting for a person: no "¿Hay algo más…?" / "¿Te funcionó?" in any wording.
            reply = trace.repair("closing_in_handoff", reply, _drop_dangling(
                _ANY_MORE_QUESTION.sub("", _CLOSING_RE.sub("", _OPTIONS_RE.sub("", reply))).strip()) or reply)
        if user_id in _HANDOFF_WHATSAPP_CHATS and "promo" not in req.message.lower():
            reply = trace.repair("without_promotions", reply, _without_promotions(reply) or _GOODBYE_FALLBACK)
        if _MORE_QUESTION in prev_reply.lower() and _answer_kind(req.message) == "no":
            reply = trace.repair("without_new_customer_promo", reply,
                                 _without_new_customer_promo(reply) or _GOODBYE_FALLBACK)
        answers_feedback = _FEEDBACK_QUESTION in prev_reply.lower() and bool(_answer_kind(req.message))
        if (_closes_chat(prev_reply, req.message) or classified["outcome"] == "implicit_positive") \
                and not answers_feedback and not pending_raw and "promo" not in req.message.lower():
            # A goodbye — or "en un rato paso" — never asks "¿Te funcionó?" /
            # "¿algo más?" back, nor sells (a first-purchase 2x1 to a returning
            # customer, 1 of 3 live runs, 2026-11-09).
            reply = trace.repair("goodbye_only", reply, _goodbye_only(reply))
        if not (_FEEDBACK_QUESTION in prev_reply.lower() and _answer_kind(req.message) == "yes"):
            # "¿Hay algo más…?" only follows a "sí" to "¿Te funcionó?": Gemini
            # added it to 5 of 12 plain answers (2026-11-09).
            reply = trace.repair("any_more_question", reply,
                                 _drop_dangling(_ANY_MORE_QUESTION.sub("", reply).strip()) or reply)
        reply = trace.repair("closing_options", reply, _fix_closing_options(reply))
        stage, feedback = _conversation_stage(prev_reply, req.message, reply,
                                              pending_action.capability if pending_action else None)
    else:
        trace.error = "empty_reply"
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
