"""One structured log line per WhatsApp turn (docs/whatsapp-agents-structure.md §3.7): which prompt,
tools, capability and repairs produced a reply, and where the time and tokens went.

Never the phone, name, message, reply or action fields. Observes only: nothing here may change
or break a reply, so every hook swallows its own errors."""
from __future__ import annotations

import functools
import hashlib
import hmac
import json
import logging
import time
import uuid
from contextvars import ContextVar
from importlib.metadata import version
from types import SimpleNamespace

from config import settings
from metering import UsageMeter
from retrieval.contracts import CONTRACTS

logger = logging.getLogger("whatsapp_trace")
# main.py logs from WARNING up; without this the line would never be written.
logger.setLevel(logging.INFO)



class _CountRetries(logging.Filter):
    """google-genai retries a 5xx on its own and only says so in this INFO line. Counted for the
    turn, then dropped unless the app logs INFO: without it a slow turn can't be explained."""
    def filter(self, record) -> bool:
        trace = current.get()
        if trace is not None and str(record.msg).startswith("Retrying"):
            trace.model_retries += 1
        return record.levelno >= logging.getLogger().getEffectiveLevel()


_genai_logger = logging.getLogger("google_genai._api_client")
_genai_logger.setLevel(logging.INFO)
_genai_logger.addFilter(_CountRetries())

_ADK_VERSION = version("google-adk")

# The turn that just ran in this context. scripts/whatsapp_eval.py reads raw_reply from it:
# the text the model wrote, before the repairs. It is never logged.
current: ContextVar["TurnTrace | None"] = ContextVar("whatsapp_turn_trace", default=None)


def _never_break(func):
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except Exception as e:  # noqa: BLE001 — tracing must never cost a customer their reply
            logger.warning("[whatsapp_trace] %s failed: %s", func.__name__, type(e).__name__)
            return None
    return wrapper


def conversation_ref(session_key: str) -> str | None:
    """Same chat → same reference, without exposing the phone inside the session key. Keyed: a
    plain hash of a phone number can be reversed by trying them all. None without WORKER_KEY."""
    if not settings.WORKER_KEY:
        return None
    key = hmac.new(settings.WORKER_KEY.encode(), b"whatsapp-trace", hashlib.sha256).digest()
    return hmac.new(key, session_key.encode(), hashlib.sha256).hexdigest()[:16]


def prompt_hash(agent, company_id) -> str:
    """First 12 characters of the SHA-256 of the agent's composed instruction."""
    text = agent.instruction
    if callable(text):
        text = text(SimpleNamespace(state={"wa_company_id": company_id}))
    return hashlib.sha256(text.encode()).hexdigest()[:12]


class TurnTrace:
    def __init__(self, company_id: int, branch_id: int | None, session_key: str):
        self.turn_id = uuid.uuid4().hex
        self.raw_reply = ""
        self.repairs: list[str] = []
        self.tools: list[dict] = []
        self.proposed: list[str] = []
        self.refused: list[str] = []
        self.error: str | None = None
        self.model_retries = 0
        self.model_calls_ms: list[int] = []
        self.cached_tokens = 0               # part of the input Gemini served from its cache
        self._queue_seconds = 0.0
        self._mark = time.monotonic()        # when the model call in course began
        self._start = time.monotonic()
        self._calls_at: float | None = None
        self._tool_seconds = 0.0
        self._model_seconds = 0.0
        self._usage = UsageMeter(None, "", "", "")
        self._capabilities: dict[str, str] = {}   # function call id → capability
        self._fields = {"companyId": company_id, "branchId": branch_id}
        self._session_key = session_key

    def seconds(self) -> float:
        return time.monotonic() - self._start

    def started(self) -> None:
        """This customer's previous message is answered; this one begins."""
        self._queue_seconds = self.seconds()

    @_never_break
    def agent(self, runner, route: str) -> None:
        self._fields.update(route=route, agentName=runner.agent.name,
                            promptHash=prompt_hash(runner.agent, self._fields["companyId"]))
        self._mark = time.monotonic()

    @_never_break
    def event(self, event) -> None:
        now = time.monotonic()
        self._usage.add(event)
        if getattr(event, "usage_metadata", None):
            self.cached_tokens += getattr(event.usage_metadata, "cached_content_token_count", None) or 0
            self.model_calls_ms.append(int((now - self._mark) * 1000))
            self._mark = now
        self._fields["modelVersion"] = getattr(event, "model_version", None) or self._fields.get("modelVersion")
        parts = (event.content and event.content.parts) or []
        calls = [p.function_call for p in parts if p.function_call]
        if calls:
            self._calls_at = now
            for call in calls:
                if call.name == "propose_action":
                    name = (call.args or {}).get("capability")
                    # The model wrote it: only a known name goes to the log.
                    self._capabilities[call.id] = name if name in CONTRACTS else "unknown"
        responses = [p.function_response for p in parts if p.function_response]
        if responses:
            self._mark = now
        if responses and self._calls_at is not None:
            # Calls of one step share its time: that is what the customer waited.
            seconds, self._calls_at = now - self._calls_at, None
            self._tool_seconds += seconds
            for r in responses:
                body = r.response if isinstance(r.response, dict) else {}
                self.tools.append({"name": r.name, "ms": int(seconds * 1000),
                                   "ok": body.get("status") != "unavailable"})
                if r.name == "propose_action":
                    capability = self._capabilities.get(r.id, "unknown")
                    (self.proposed if body.get("proposed") else self.refused).append(capability)

    def repair(self, name: str, before: str, after: str) -> str:
        """`after`, noting that this step changed the model's text."""
        if " ".join((before or "").split()) != " ".join((after or "").split()):
            self.repairs.append(name)
        return after

    def model_done(self, seconds: float) -> None:
        self._model_seconds = max(0.0, seconds - self._tool_seconds)

    def as_dict(self) -> dict:
        return {
            "turnId": self.turn_id,
            "conversationRef": conversation_ref(self._session_key),
            **self._fields,
            "adkVersion": _ADK_VERSION,
            "toolsCalled": self.tools,
            "capabilitiesProposed": self.proposed,
            "capabilitiesRefused": self.refused,
            "repairs": self.repairs,
            "latencyMs": {"total": int(self.seconds() * 1000), "queue": int(self._queue_seconds * 1000),
                          "model": int(self._model_seconds * 1000), "tools": int(self._tool_seconds * 1000)},
            "modelCallsMs": self.model_calls_ms,
            "modelRetries": self.model_retries,
            "tokens": {"input": self._usage.input_tokens, "cachedInput": self.cached_tokens,
                       "output": self._usage.output_tokens,
                       "thoughts": self._usage.thoughts_tokens},
            "errorCode": self.error,
        }

    @_never_break
    def log(self, response=None) -> None:
        if response is not None:
            self._fields.update(stage=response.conversationStage, outcome=response.outcome)
        logger.info("[whatsapp_trace] %s", json.dumps(self.as_dict(), ensure_ascii=False))
