"""TestClient that calls like smartloans_backend does: with the shared worker key."""
from fastapi.testclient import TestClient

import main
from config import settings

KEY = "test-key"


def worker_client(monkeypatch, **kwargs) -> TestClient:
    monkeypatch.setattr(settings, "WORKER_KEY", KEY)
    return TestClient(main.app, headers={"X-Worker-Key": KEY}, **kwargs)
