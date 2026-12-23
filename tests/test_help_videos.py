"""Help video next to a chat reply (runners and backend mocked, no LLM call)."""
import asyncio
import json
from types import SimpleNamespace

import pytest
from google.genai.types import Content, Part

import main
from modules import agent_runtime, help_videos, loans
from tools import backend_api
from tests.worker_client import worker_client

VIDEOS = [{"id": 12, "title": "3 formas de encontrarse", "summary": "Cómo conseguir un préstamo", "folder": "Pedir", "topics": "ofertas"}]
FREE = {"conversationId": 1, "borrowerId": 2, "companyId": 1008, "message": "¿Cómo consigo un préstamo?"}


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    help_videos._CATALOG.clear()
    monkeypatch.setattr(help_videos, "get_help_videos", lambda *_: VIDEOS)


def _video_runner(monkeypatch, text, seen=None):
    async def run_async(*, user_id, session_id, new_message, **_):
        if seen is not None:
            seen.append(json.loads(new_message.parts[0].text))
        yield SimpleNamespace(is_final_response=lambda: True, content=Content(role="model", parts=[Part(text=text)]))
    monkeypatch.setattr(agent_runtime._help_video_runner, "run_async", run_async)


def _reply(monkeypatch, text="Hola", error=None):
    async def reply(_req):
        if error:
            raise error
        return text
    monkeypatch.setattr(loans, "_reply", reply)


def _recommend(role="borrower", message="¿Cómo consigo un préstamo?"):
    return asyncio.run(help_videos.recommend(1008, role, message))


@pytest.mark.parametrize("extra", [{}, {"topic": "account"}, {"speakerRole": "lender"}])
def test_both_chat_paths_return_the_video(monkeypatch, extra):
    _reply(monkeypatch)
    _video_runner(monkeypatch, '```json\n{"videoId": 12}\n```')
    body = worker_client(monkeypatch).post("/negotiate", json={**FREE, **extra}).json()
    assert body == {"reply": "Hola", "videoId": 12}


@pytest.mark.parametrize("text", ['{"videoId": 99}', '{"videoId": true}', '{"videoId": "12"}', '{"videoId": null}', "ninguno", ""])
def test_only_an_id_from_the_catalog_is_returned(monkeypatch, text):
    _video_runner(monkeypatch, text)
    assert _recommend() is None


def test_model_failure_or_slowness_never_loses_the_reply(monkeypatch):
    _reply(monkeypatch)

    async def slow(**_):
        await asyncio.sleep(5)
        yield
    monkeypatch.setattr(agent_runtime._help_video_runner, "run_async", slow)
    monkeypatch.setattr(help_videos, "TIMEOUT_SECONDS", 0.05)
    assert worker_client(monkeypatch).post("/negotiate", json=FREE).json() == {"reply": "Hola", "videoId": None}


def test_no_catalog_means_no_model_call(monkeypatch):
    seen = []
    _video_runner(monkeypatch, '{"videoId": 12}', seen)

    def down(*_):
        raise RuntimeError("404")
    monkeypatch.setattr(help_videos, "get_help_videos", down)
    assert _recommend() is None and seen == []


def test_catalog_is_kept_per_company_and_audience(monkeypatch):
    calls = []
    monkeypatch.setattr(help_videos, "get_help_videos", lambda c, a: calls.append((c, a)) or VIDEOS)
    _video_runner(monkeypatch, '{"videoId": null}')
    for role in ("borrower", "borrower", "lender"):
        _recommend(role)
    assert calls == [(1008, "borrower"), (1008, "lender")]


def test_unknown_role_gets_no_video(monkeypatch):
    _video_runner(monkeypatch, '{"videoId": 12}')
    assert _recommend("juridical") is None


def test_catalog_request_and_fields(monkeypatch):
    sent = {}

    def post(path, body):
        sent.update(path=path, body=body)
        return {"helpVideos": [{"helpVideoId": 12, "title": "T", "summary": "S", "folder": "F", "topics": None, "blobPath": "x"}, {}]}
    monkeypatch.setattr(backend_api, "_post", post)
    assert backend_api.get_help_videos(1008, "lender") == [{"id": 12, "title": "T", "summary": "S", "folder": "F", "topics": ""}]
    assert sent == {"path": "/helpVideos", "body": {"helpVideos": [{"action": "catalog", "companyId": 1008, "audience": "lender"}]}}
