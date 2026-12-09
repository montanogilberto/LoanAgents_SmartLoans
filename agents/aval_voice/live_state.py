"""
What the bridge really heard on a live call, for the agent's tools to check.

The model's own account of the call is not evidence: on a real call (2026-11-07)
the customer's reply was transcribed as "<noise>" and the model still passed
"sí" to confirm_customer_identity. The bridge (voice/aval_bridge.py) records the
customer's transcribed speech here, keyed by the ADK session id, and the tools
read it back. In-process only — one entry per live call, removed when it ends.
"""
from __future__ import annotations

import contextvars
import time
from dataclasses import dataclass, field


@dataclass
class _Call:
    customer: list[tuple[float, str]] = field(default_factory=list)   # (monotonic time, text)
    proposed_at: float | None = None
    asked_anything_else: bool = False     # end_call has already held the call once
    agent_turn_ended_at: float | None = None   # when the agent last finished a turn
    question_at: float = 0.0               # a tool handed the agent its question
    question_said_at: float | None = None  # the agent finished the turn that asked it


_CALLS: dict[str, _Call] = {}
# Set by the bridge before its tasks start, so the live connection knows its call.
current_session: contextvars.ContextVar[str | None] = contextvars.ContextVar("aval_session", default=None)


def hear(text: str) -> None:
    add_customer_text(current_session.get(), text)


def register(session_id: str) -> None:
    _CALLS[session_id] = _Call()


def unregister(session_id: str) -> None:
    _CALLS.pop(session_id, None)


def is_live(session_id: str | None) -> bool:
    return session_id in _CALLS


def add_customer_text(session_id: str, text: str, at: float | None = None) -> None:
    call = _CALLS.get(session_id)
    if call is not None and text:
        call.customer.append((at if at is not None else time.monotonic(), text))


def customer_text_since(session_id: str, since: float, sep: str = "") -> str:
    """The person's words since `since`. sep="" keeps word fragments together; sep=" " separates
    pieces that came without their own space."""
    call = _CALLS.get(session_id)
    return sep.join(t for at, t in call.customer if at >= since).strip() if call else ""


def mark_agent_turn_end(session_id: str, at: float | None = None) -> None:
    call = _CALLS.get(session_id)
    if call is not None:
        call.agent_turn_ended_at = at if at is not None else time.monotonic()
        if call.question_said_at is None:
            call.question_said_at = call.agent_turn_ended_at


def mark_question(session_id: str, at: float | None = None) -> None:
    call = _CALLS.get(session_id)
    if call is not None:
        call.question_at, call.question_said_at = (at if at is not None else time.monotonic()), None


def question_asked_at(session_id: str) -> float:
    """Speech after this answers the current question: an earlier "sí" doesn't count."""
    call = _CALLS.get(session_id)
    if call is None:
        return 0.0
    return call.question_said_at if call.question_said_at is not None else call.question_at


def mark_proposal(session_id: str, at: float | None = None) -> None:
    call = _CALLS.get(session_id)
    if call is not None:
        call.proposed_at = at if at is not None else time.monotonic()


def may_end_call(session_id: str) -> bool:
    """False only the FIRST time the agent tries to hang up right after an
    agreement, before the customer has said anything since. Never twice — a
    silent customer must not keep the call open."""
    call = _CALLS.get(session_id)
    if call is None or call.proposed_at is None or call.asked_anything_else:
        return True
    if any(at > call.proposed_at for at, _ in call.customer):
        return True
    call.asked_anything_else = True
    return False


def session_id_of(tool_context) -> str | None:
    try:
        return tool_context._invocation_context.session.id   # ADK keeps no public accessor
    except AttributeError:
        return None
