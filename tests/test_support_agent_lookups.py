"""The support agent's account lookups run at the same time, and the model still sees the same tools."""
import asyncio
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from google.adk.tools import FunctionTool  # noqa: E402

from agents.support.agent import support_agent  # noqa: E402
from tools import backend_api  # noqa: E402
from tools.threaded import threaded  # noqa: E402


def test_lookups_overlap(monkeypatch):
    # Every lookup waits for the others: one at a time, the barrier breaks.
    barrier = threading.Barrier(3, timeout=5)

    def post(_path, _body):
        barrier.wait()
        return {}

    monkeypatch.setattr(backend_api, "_post", post)
    tools = {t.name: t for t in support_agent.tools}

    async def go():
        args = {"client_id": 1, "company_id": 1}
        return await asyncio.gather(*(tools[n].run_async(args=dict(args), tool_context=None)
                                      for n in ("get_client_loans", "get_wallet_balance", "get_bank_accounts")))

    assert asyncio.run(go()) == [[], {}, []]


def test_the_model_sees_the_same_declarations():
    for tool in support_agent.tools:
        plain = getattr(backend_api, tool.name)
        assert tool._get_declaration() == FunctionTool(func=plain)._get_declaration()
        assert tool._get_declaration() == FunctionTool(func=threaded(plain))._get_declaration()
