"""Tags each customer message with a topic and how they took the previous reply
(agents/whatsapp_topic). Never delays or breaks the reply."""

import asyncio
import logging

from agents.whatsapp_topic.prompt import OUTCOMES as WHATSAPP_OUTCOMES, TOPICS as WHATSAPP_TOPICS
from modules.agent_runtime import _run_one_shot_json, _whatsapp_topic_runner

# Same logger name as before the split, so Azure log lines and searches don't change.
logger = logging.getLogger("main")


# The topic tag must never delay or break the customer's reply.
_WHATSAPP_TOPIC_TIMEOUT_SECONDS = 10


async def _classify_whatsapp_message(message: str, previous_reply: str | None) -> dict:
    """{"topic", "outcome"} for one customer message, each None when the
    classifier failed, timed out or answered something off the list."""
    try:
        result = await asyncio.wait_for(
            _run_one_shot_json(_whatsapp_topic_runner, "loan_agents_whatsapp_topic", "whatsapp_topic_result",
                               {"message": message, "previousReply": previous_reply or None}),
            timeout=_WHATSAPP_TOPIC_TIMEOUT_SECONDS)
    except Exception:
        logger.exception("[whatsapp_topic] classification failed")
        return {"topic": None, "outcome": None}
    topic, outcome = result.get("topic"), result.get("outcome")
    return {"topic": topic if topic in WHATSAPP_TOPICS else None,
            "outcome": outcome if outcome in WHATSAPP_OUTCOMES and outcome != "none" else None}


async def _classify_whatsapp_topic(message: str, previous_reply: str | None) -> str | None:
    return (await _classify_whatsapp_message(message, previous_reply))["topic"]
