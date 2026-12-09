"""
One ADK session service per process (modules/sessions.py). Before 2026-11-30 each of
loan_collections, proof_documents, smart_score, the three voice bridges and the
website intake made its own InMemorySessionService. No LLM call.
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))


def test_only_modules_sessions_creates_a_session_service():
    creators = []
    for p in ROOT.rglob("*.py"):
        rel = p.relative_to(ROOT).as_posix()
        if rel.startswith(("tests/", "scripts/", "venv/", ".venv/")) or "__pycache__" in rel:
            continue
        if re.search(r"\b(InMemorySessionService|DatabaseSessionService|VertexAiSessionService)\(", p.read_text(encoding="utf-8")):
            creators.append(rel)
    assert creators == ["modules/sessions.py"]


def test_every_runner_uses_the_shared_service():
    import main  # noqa: F401 — loads every module that builds a runner
    from google.adk.runners import Runner
    from modules.sessions import _session_service
    from modules import agent_runtime, loan_collections, proof_documents, smart_score
    from voice import aval_bridge, collections_bridge, twilio_bridge

    runners = [v for m in (agent_runtime, loan_collections, proof_documents, smart_score,
                           twilio_bridge, collections_bridge, aval_bridge)
               for v in vars(m).values() if isinstance(v, Runner)]
    assert len(runners) == 26 + 1 + 4 + 1 + 3
    assert all(r.session_service is _session_service for r in runners)


def test_app_names_stay_distinct_per_module():
    """Sharing the service is safe because each module keys its sessions by its own app_name."""
    from modules import loan_collections, proof_documents, smart_score
    from voice import aval_bridge, collections_bridge, twilio_bridge
    from agents.business_intake import runner as intake_runner
    from modules import agent_runtime
    from google.adk.runners import Runner

    runtime_apps = {v.app_name for v in vars(agent_runtime).values() if isinstance(v, Runner)}
    others = [loan_collections.APP_NAME, proof_documents.APP_NAME, smart_score.APP_NAME,
              twilio_bridge.APP_NAME, collections_bridge.APP_NAME, aval_bridge.APP_NAME, intake_runner._APP]
    assert len(set(others)) == len(others)
    assert not runtime_apps & set(others)
