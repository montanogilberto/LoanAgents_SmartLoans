"""WhatsApp: customer conversations (reservations / campaign) and the POS insights summary."""

from fastapi import APIRouter

from modules.agent_runtime import _run_one_shot_json, _whatsapp_insights_runner
from modules.whatsapp_conversation import support_whatsapp_reservations
from schemas.whatsapp import (
    WhatsAppCommonDoubt, WhatsAppInsightsRequest, WhatsAppInsightsResponse, WhatsAppReservationsResponse,
)

router = APIRouter()

# The reservations turn lives in modules/whatsapp_conversation.py, unchanged (its docstring is this
# endpoint's OpenAPI description). Registered without a wrapper so handler, name and docs stay the same.
router.post("/support/whatsapp-reservations", response_model=WhatsAppReservationsResponse)(support_whatsapp_reservations)


# Bounds the prompt: enough to see patterns, far below the model's context.
_WHATSAPP_INSIGHTS_MAX_MESSAGES = 500


_WHATSAPP_INSIGHTS_MAX_CHARS = 300


@router.post("/support/whatsapp-insights", response_model=WhatsAppInsightsResponse)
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
