"""Reference WhatsApp chat — a personal reference answers whether they know the applicant (modules/whatsapp_reference.py).

Only PROPOSES an answer, checked in code against the person's own messages (agents/reference_voice/rules.py);
smartloans_backend stores it and decides whether the relationship matches the one the client gave. The agent never
knows that one."""
from google.adk.agents import Agent
from google.adk.tools import FunctionTool, ToolContext

from agents.reference_voice import rules
from agents.reference_whatsapp.prompt import INSTRUCTION
from tools.pending_actions import propose_action as _propose_action

_ASK = {"relationship": "Pregunta qué relación tienen; todavía no la dijo con sus palabras.",
        "knows": "No queda claro si la conoce. Pregúntalo sin sugerir la respuesta.",
        "busy": "No puede responder ahora: dile que está bien, que puede contestar cuando quiera, y agradécele. No preguntes "
                "nada más ni prometas que no le escribiremos.",
        "stop_not_said": "No pidió que dejemos de contactarla. Pregunta si conoce a la persona."}

# State of one turn, written by modules/whatsapp_reference.py before the model runs. Both tools read the SAME text:
#   reference_message  this turn's message, alone — never the whole chat, so an old message can't change the answer;
#   reference_knew     in an earlier message they said they know the person (the only thing the chat remembers);
#   reference_answer   None at the start of each turn; set once an answer is proposed.


def record_reference_answer(answer: str, relationship: str, tool_context: ToolContext) -> dict:
    """Records the person's answer, from their own latest message. Call it once per message.

    Args:
        answer: "KNOWS", "DOES_NOT_KNOW", "REFUSED" or "OPTED_OUT".
        relationship: With KNOWS: "FAMILY", "FRIEND", "WORK", "NEIGHBOR" or "OTHER"; "" otherwise.

    Returns:
        {"recorded": true} or {"recorded": false, "error": what to write to the person}.
    """
    state = tool_context.state
    if state.get("reference_answer"):
        return {"recorded": False, "error": "Ya quedó registrada. No escribas nada más."}
    checked, detail = rules.check(answer, relationship, state.get("reference_message"), bool(state.get("reference_knew")))
    if checked is None:
        return {"recorded": False, "error": _ASK[detail]}
    out = _propose_action("REFERENCE_ANSWER", {"answer": checked, **({"relationship": detail} if detail else {})},
                          "Respuesta de la referencia", tool_context)
    if not out.get("proposed"):
        return {"recorded": False, "error": "; ".join(out.get("errors") or [])}
    state["reference_answer"] = checked
    return {"recorded": True}


def other_topic(tool_context: ToolContext) -> dict:
    """Call it when the message has nothing to do with being a reference. Write nothing: another assistant answers.

    Returns:
        {"passed": true} or {"passed": false, "error": what to write to the person}.
    """
    state = tool_context.state
    message = state.get("reference_message")
    if state.get("reference_answer") or rules.about_the_question(message):
        e = rules.evidence(message)
        return {"passed": False, "error": _ASK["busy" if e.busy else "relationship"]}
    state["reference_other_topic"] = True
    return {"passed": True}


reference_whatsapp_agent = Agent(
    name="reference_whatsapp_agent",
    description=("WhatsApp chat with a personal reference: asks whether they know the applicant and how, and PROPOSES a "
                 "REFERENCE_ANSWER. Never says whether it matches."),
    model="gemini-2.5-flash",
    instruction=lambda _ctx: INSTRUCTION,
    tools=[FunctionTool(func=record_reference_answer), FunctionTool(func=other_topic)],
)
