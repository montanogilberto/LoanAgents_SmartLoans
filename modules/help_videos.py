"""Which help video goes with a chat reply (Videoteca; posgmo-factory PRD helpVideo).

Its own step next to the reply, not a rule in the support prompt: a borrower's free
message runs the negotiation pipeline and never reaches the Support Agent, and that is
the person who asks "¿cómo consigo un préstamo?". It runs at the same time as the reply,
so the person doesn't wait longer, and any failure means no video, never no reply.
"""
import asyncio
import logging
import time

from modules import agent_runtime
from tools.backend_api import get_help_videos

logger = logging.getLogger(__name__)

AUDIENCES = ("borrower", "lender")
CATALOG_SECONDS = 300
FAILED_CATALOG_SECONDS = 60
# The backend waits 20 s for /negotiate: the video must never be what makes it late.
TIMEOUT_SECONDS = 8
_CATALOG: dict[tuple[int, str], tuple[float, list[dict]]] = {}


def _catalog(company_id: int, audience: str) -> list[dict]:
    """The published videos for this audience, read again every 5 minutes."""
    key = (company_id, audience)
    expires, videos = _CATALOG.get(key, (0.0, []))
    if time.monotonic() < expires:
        return videos
    try:
        videos, seconds = get_help_videos(company_id, audience), CATALOG_SECONDS
    except Exception as e:  # noqa: BLE001 — the backend may not have /helpVideos yet
        logger.warning("[help_videos] catalog unavailable: %s", type(e).__name__)
        videos, seconds = [], FAILED_CATALOG_SECONDS
    _CATALOG[key] = (time.monotonic() + seconds, videos)
    return videos


async def _pick(company_id: int, role: str, message: str) -> int | None:
    videos = await asyncio.to_thread(_catalog, company_id, role)
    if not videos:
        return None
    result = await agent_runtime._run_one_shot_json(
        agent_runtime._help_video_runner, "loan_agents_help_video", "help_video_result",
        {"message": message, "role": role, "videos": videos})
    video_id = result.get("videoId")
    # Only an id from the list that was sent: the model can't make up a video.
    if isinstance(video_id, bool) or video_id not in {v["id"] for v in videos}:
        return None
    return video_id


async def recommend(company_id: int, role: str, message: str) -> int | None:
    """The helpVideoId to show with the reply, or None. Never raises."""
    if role not in AUDIENCES or not message.strip():
        return None
    try:
        return await asyncio.wait_for(_pick(company_id, role, message), TIMEOUT_SECONDS)
    except Exception as e:  # noqa: BLE001 — type only: the message is the person's text
        logger.warning("[help_videos] no recommendation: %s", type(e).__name__)
        return None
