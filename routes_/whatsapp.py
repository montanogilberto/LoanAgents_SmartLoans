"""WhatsApp: customer conversations (reservations / campaign) and the POS insights summary.
Server-to-server, X-Worker-Key only."""
import logging

from fastapi import APIRouter, Depends, HTTPException
from google.genai.errors import APIError

from modules import whatsapp_conversation, whatsapp_insights, whatsapp_reference, worker_auth
from schemas.whatsapp import (
    WhatsAppInsightsRequest, WhatsAppInsightsResponse, WhatsAppReferenceRequest, WhatsAppReferenceResponse,
    WhatsAppReservationsRequest, WhatsAppReservationsResponse,
)
from tools.model_errors import TurnAborted, model_error_code

logger = logging.getLogger(__name__)

router = APIRouter(dependencies=[Depends(worker_auth.authorized)])


@router.post("/support/whatsapp-reservations", response_model=WhatsAppReservationsResponse)
async def support_whatsapp_reservations(req: WhatsAppReservationsRequest) -> WhatsAppReservationsResponse:
    """A business's customers chatting on WhatsApp: shows its service catalog
    and free slots, and proposes a CREATE_RESERVATION. smartloans_backend/modules/
    whatsappReservations.py books it only after the customer's "sí".

    The session is keyed by phone so the chat keeps its history. Because it
    persists, a proposal from an earlier turn stays in session.state — so
    pendingAction is read from THIS turn's events only, never from state.

    Keyed by company + branch + phone: the same customer chatting with two
    branches (two WhatsApp numbers) gets two separate conversations.

    When Gemini fails or the turn passes one of its limits: 503 with detail.code = why (tools/model_errors.py)."""
    try:
        return await whatsapp_conversation.support_whatsapp_reservations(req)
    except APIError as e:
        code = model_error_code(e)
        # Not Google's message: it can carry the API key.
        logger.error("[whatsapp_reservations] model call failed | reason=%s http=%s status=%s", code, e.code, e.status)
        raise HTTPException(status_code=503, detail={"code": code}) from None
    except TurnAborted as e:
        logger.error("[whatsapp_reservations] turn stopped | reason=%s", e.code)
        raise HTTPException(status_code=503, detail={"code": e.code}) from None


@router.post("/support/whatsapp-insights", response_model=WhatsAppInsightsResponse)
async def support_whatsapp_insights(req: WhatsAppInsightsRequest) -> WhatsAppInsightsResponse:
    """POS "¿Qué quieren mis clientes?": summarizes a period of WhatsApp
    customer messages for one company — common doubts with a suggested
    action, and needs the business doesn't cover. Advisory, read-only; the
    backend never stores it or sends it to customers."""
    return await whatsapp_insights.support_whatsapp_insights(req)


@router.post("/support/whatsapp-reference", response_model=WhatsAppReferenceResponse)
async def support_whatsapp_reference(req: WhatsAppReferenceRequest) -> WhatsAppReferenceResponse:
    """A personal reference answering on WhatsApp whether they know the client
    (smartloans_backend creditAssessment.reference_whatsapp_reply, X-Worker-Key).
    Advisory: the backend stores the answer and decides whether it matches."""
    return await whatsapp_reference.whatsapp_reference(req)
