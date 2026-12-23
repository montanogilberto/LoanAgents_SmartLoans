"""
never_raise — a read tool that fails tells the model so, instead of crashing
the whole agent turn.

Found 2026-11-02: a customer wrote "cita" right after smartloans_backend
restarted; get_reservation_services timed out (httpx.ReadTimeout, 15 s), the
exception escaped the tool, the route returned 500 and the backend sent the
customer "Perdón, tuve un problema para responderte". The prompt already says
"when a tool fails, say briefly you couldn't check that right now" — the model
just never got the chance.

Only for READ tools: a write must surface its error, not be retried or hidden.
"""
import asyncio
import functools
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context

from tools.backend_api import request_deadline

logger = logging.getLogger(__name__)

READ_SECONDS = 5.0
# Its own threads: a slow backend must not take the ones the rest of the app uses. When all are busy,
# a read waits in line and gives up at its limit; one that gave up is never started.
_POOL = ThreadPoolExecutor(max_workers=32, thread_name_prefix="read-tool")

UNAVAILABLE = {
    "status": "unavailable",
    "error": "No se pudo consultar en este momento (el sistema tardó demasiado o falló). "
             "No es un dato del negocio: no digas que no hay; ofrece intentarlo de nuevo en un momento.",
}


def never_raise(func):
    """Wrap a sync read tool: any exception → UNAVAILABLE (logged). functools.wraps keeps
    the name, docstring and signature (incl. tool_context) that ADK builds the declaration from."""
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except Exception as e:  # noqa: BLE001 — any failure of a read tool is reported, never raised
            logger.warning("[tool] %s failed: %s: %s", func.__name__, type(e).__name__, str(e)[:200])
            return dict(UNAVAILABLE)
    return wrapper


async def run_bounded(func, *args, **kwargs):
    """A blocking read, in a thread and with a time limit. ADK runs sync tools on the event
    loop, so without this one slow backend call freezes every open chat.

    Giving up here doesn't stop a thread already running: its request ends at the same deadline and
    no new one starts. So only reads that write nothing but their return value may run here."""
    context = copy_context()
    context.run(request_deadline.set, time.monotonic() + READ_SECONDS)
    call = functools.partial(context.run, func, *args, **kwargs)
    return await asyncio.wait_for(asyncio.get_running_loop().run_in_executor(_POOL, call), READ_SECONDS)


def read_tool(func):
    """never_raise for the chat agents: also off the event loop, and "unavailable" after READ_SECONDS."""
    safe = never_raise(func)

    @functools.wraps(func)
    async def wrapper(*args, **kwargs):
        try:
            return await run_bounded(safe, *args, **kwargs)
        except TimeoutError:
            logger.warning("[tool] %s took more than %s s", func.__name__, READ_SECONDS)
            return dict(UNAVAILABLE)
    return wrapper
