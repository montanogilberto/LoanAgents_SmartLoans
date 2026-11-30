"""POS 'Soporte' chat turns: the reply and the proposal come from THIS turn's events."""
from google.genai.types import Content


async def _run_support_turn(runner, user_id: str, session_id: str, message: Content) -> tuple[str, dict | None]:
    """Runs one turn and returns (reply, pending_action) from its own events.

    The session persists per conversation, so its state still holds the previous turn's
    reply (output_key) and proposal (pending_action). Read from state, an empty model turn
    re-sent the old reply, and a proposal came back on every later turn until another one
    replaced it (2026-11-30) — the same bug /support/whatsapp-reservations fixed.

    The reply is the final response's text, exactly what output_key would have saved
    ("" when the turn is empty). The proposal is what propose_action wrote during this
    turn (its event's state_delta), or None."""
    reply, pending = "", None
    async for event in runner.run_async(user_id=user_id, session_id=session_id, new_message=message):
        delta = event.actions.state_delta if event.actions else {}
        if "pending_action" in delta:
            pending = delta["pending_action"]
        if event.is_final_response() and event.content and event.content.parts:
            text = "".join(p.text or "" for p in event.content.parts if not getattr(p, "thought", False)).strip()
            if text:
                reply = text
    return reply, pending
