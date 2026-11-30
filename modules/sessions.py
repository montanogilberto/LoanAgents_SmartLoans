"""
The ONE ADK session service of this process, and the session helpers.

Every runner — HTTP endpoints, WhatsApp chats, loan collections, proof documents,
smartScore, the three voice bridges and the website intake — uses this instance.
Each keeps its own app_name, so their sessions never mix. Before 2026-11-30 there
were eight InMemorySessionService instances, one per module.

Kept free of agent imports on purpose: agents/business_intake/runner.py uses it,
and modules/agent_runtime.py (which imports every agent) re-exports it.

Still in memory: a restart forgets every chat, and two workers would not share
sessions. Swapping this one instance is the single place to change that.
"""
from contextlib import asynccontextmanager

from google.adk.sessions import InMemorySessionService

_session_service = InMemorySessionService()


async def _drop_session(*, app_name: str, user_id: str, session_id: str) -> None:
    """Deletes a session, and the empty per-user dict InMemorySessionService keeps after a
    user's last session is gone (one-shot user ids are unique per request, so those dicts
    would otherwise pile up)."""
    await _session_service.delete_session(app_name=app_name, user_id=user_id, session_id=session_id)
    users = _session_service.sessions.get(app_name, {})
    if user_id in users and not users[user_id]:
        del users[user_id]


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
        await _drop_session(app_name=app_name, user_id=user_id, session_id=session.id)
