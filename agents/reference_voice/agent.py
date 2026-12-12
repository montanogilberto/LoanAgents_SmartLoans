"""Reference call — asks a personal reference whether they know the applicant (voice/reference_bridge.py).

Proposes a REFERENCE_ANSWER; smartloans_backend stores it and decides whether the relationship matches the one the
client gave (the agent is never told it). Identity and every answer are checked in code against what the bridge
heard, like aval_voice, whose live-call state and Live model it reuses.
"""
from google.adk.agents import Agent
from google.adk.tools import FunctionTool, ToolContext

from agents.aval_voice import live_state
from agents.aval_voice.agent import _heard, _may_wait, LiveGemini, VOICE_MODEL, VOICE_THINKING_BUDGET
from agents.common.spanish_evidence import says_full_name, words
from agents.reference_voice import rules
from agents.reference_voice.prompt import INSTRUCTION
from tools.pending_actions import propose_action as _propose_action


async def confirm_reference_identity(what_they_said: str, tool_context: ToolContext) -> dict:
    """Call this when the person has told you their full name. Returns why you're calling — you don't have it
    before, so a wrong person can't hear it.

    Args:
        what_they_said: Their exact words (e.g. "Ana Pérez López"). A hint only: the check reads what the bridge
            heard, never this.

    Returns:
        {"confirmed": true, "say": ...} or {"confirmed": false, "error": ...}.
    """
    state, sid = tool_context.state, live_state.session_id_of(tool_context)
    name = state.get("reference_name")
    if not says_full_name(await _heard(sid, 0.0, lambda t: says_full_name(t, name)), name):
        if _may_wait(state, "reference_identity_waits", sid):
            return {"confirmed": False, "retry": True, "say": "Un momento, por favor.",
                    "instruction": "Di eso y llama de nuevo confirm_reference_identity; aún no digas que no coincide."}
        return {"confirmed": False, "error": "No coincide el nombre completo. No digas el motivo de la llamada."}
    state["voice_identity_confirmed"] = True
    live_state.mark_question(sid)
    return {"confirmed": True, "say": rules.say_why(state.get("reference_applicant_name") or "",
                                                    state.get("reference_company_name") or "")}


async def record_answer(answer: str, relationship: str, their_words: str, tool_context: ToolContext) -> dict:
    """Records whether they know the person and returns what to say next.

    Args:
        answer: "KNOWS", "DOES_NOT_KNOW", "REFUSED" (would rather not answer) or "OPTED_OUT" (asked not to be
            contacted again).
        relationship: With KNOWS: "FAMILY", "FRIEND", "WORK", "NEIGHBOR" or "OTHER", from their words; "" otherwise.
        their_words: Their exact words. A hint only: the check reads what the bridge heard, never this.

    Returns:
        {"recorded": true, "say": ...} or {"recorded": false, "say" or "error": ...}.
    """
    state, sid = tool_context.state, live_state.session_id_of(tool_context)
    if state.get("reference_answer"):
        return {"recorded": False, "error": "already recorded: say goodbye and call end_call"}
    if not state.get("voice_identity_confirmed") and answer != rules.OPTED_OUT:
        return {"recorded": False, "error": "identity is not confirmed"}
    if answer not in (rules.KNOWS, rules.DOES_NOT_KNOW, rules.REFUSED, rules.OPTED_OUT):
        return {"recorded": False, "error": "answer must be KNOWS, DOES_NOT_KNOW, REFUSED or OPTED_OUT"}
    # Everything since we said why we call: "sí" and then "es mi primo" are one answer. A stop counts at any time.
    since = 0.0 if answer == rules.OPTED_OUT else _asked_since(state, sid)
    heard = await _heard(sid, since, lambda t: _settled(rules.check(answer, relationship, t)))
    checked, detail = rules.check(answer, relationship, heard)
    if checked is None:
        if not words(heard) and _may_wait(state, "reference_waits", sid):
            return {"recorded": False, "retry": True, "say": "Un momento, por favor.",
                    "instruction": "Di eso y llama de nuevo record_answer con lo mismo."}
        if detail == "busy":
            state["reference_busy"] = True
            return {"recorded": False, "error": "No puede o no quiere hablar ahora: dile que está bien, agradécele, despídete y llama "
                                                "end_call. No insistas ni prometas que no se le volverá a contactar."}
        if detail == "stop_not_said":
            return {"recorded": False, "error": "No pidió que dejemos de llamarle: no lo prometas. Sigue con lo que "
                                                "preguntaste, o despídete si ya no quiere hablar."}
        if detail == "relationship":
            return {"recorded": False, "say": rules.ASK_RELATIONSHIP}
        # Unclear or contradictory: the next answer stands on its own, not added to this one.
        live_state.mark_question(sid)
        state["reference_asked_at"] = None
        return {"recorded": False, "error": "No se escuchó una respuesta clara. Pregunta una sola vez más si conoce a la "
                                            "persona, sin sugerir la respuesta; si sigue sin quedar claro, despídete."}
    out = _propose_action("REFERENCE_ANSWER", {"answer": checked, **({"relationship": detail} if detail else {})},
                          "Respuesta de la referencia", tool_context)
    if not out.get("proposed"):
        return {"recorded": False, "error": "; ".join(out.get("errors") or [])}
    state["reference_answer"] = checked
    return {"recorded": True, "say": rules.SAY_RESULT[checked]}


def _settled(result) -> bool:
    """Nothing more to wait for. "relationship" isn't: "sí…" may still be followed by "es mi primo"."""
    return result[0] is not None or result[1] == "busy"


def _asked_since(state, sid) -> float:
    if state.get("reference_asked_at") is None:
        state["reference_asked_at"] = live_state.question_asked_at(sid)
    return state["reference_asked_at"]


def end_call(tool_context: ToolContext) -> dict:
    """Hangs up the call. Call it only AFTER you've said goodbye — the line is closed as soon as your goodbye has
    finished playing.

    Returns:
        {"ending": true}
    """
    state = tool_context.state
    if state.get("voice_identity_confirmed") and not state.get("reference_answer") \
            and not state.get("reference_busy") and not state.get("reference_end_held"):
        state["reference_end_held"] = True      # held once: the person can always leave
        return {"ending": False, "error": "No registraste nada. Si la persona respondió, llama record_answer; si no quiso, "
                                          "llama end_call otra vez sin repetir la despedida."}
    state["voice_end_call"] = True
    return {"ending": True}


reference_voice_agent = Agent(
    name="reference_voice_agent",
    description=("Live call to a personal reference: confirms identity, asks whether they know the applicant and how, "
                 "and PROPOSES a REFERENCE_ANSWER. Never says whether it matches."),
    model=LiveGemini(model=VOICE_MODEL,
                     thinking_budget=int(VOICE_THINKING_BUDGET) if VOICE_THINKING_BUDGET else None),
    instruction=lambda _ctx: INSTRUCTION,
    tools=[FunctionTool(func=confirm_reference_identity), FunctionTool(func=record_answer), FunctionTool(func=end_call)],
)
