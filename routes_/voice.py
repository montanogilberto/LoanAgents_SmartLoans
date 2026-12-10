"""Live phone calls: Twilio Media Streams <-> Gemini Live. The call logic stays in voice/
(each bridge refuses the socket unless Twilio's signature and our signed call token check out)."""
from fastapi import APIRouter, WebSocket

from voice import aval_bridge, collections_bridge, reference_bridge, twilio_bridge

router = APIRouter()


@router.websocket("/voice/twilio-stream")
async def twilio_stream(ws: WebSocket) -> None:
    """Voice secretary calls."""
    await twilio_bridge.twilio_stream(ws)


@router.websocket("/voice/collections-stream")
async def collections_stream(ws: WebSocket) -> None:
    """Loan collections calls: off until its own secret is set."""
    await collections_bridge.twilio_stream(ws)


@router.websocket("/voice/aval-stream")
async def aval_stream(ws: WebSocket) -> None:
    """Calls to a proposed aval: off until AVAL_CALL_SECRET is set."""
    await aval_bridge.twilio_stream(ws)


@router.websocket("/voice/reference-stream")
async def reference_stream(ws: WebSocket) -> None:
    """Calls to a personal reference (the aval's call secret, token purpose "reference")."""
    await reference_bridge.twilio_stream(ws)
