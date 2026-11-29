"""
The API contract (paths, methods, request/response schemas, defaults) must not
change by accident — e.g. while main.py is split into modules
(docs/main-refactor-blueprint.md). A deliberate contract change regenerates the
snapshot and the diff shows up in review:

    UPDATE_OPENAPI_SNAPSHOT=1 python -m pytest -q tests/test_openapi_contract.py
"""
import json
import os
from pathlib import Path

SNAPSHOT = Path(__file__).parent / "openapi_snapshot.json"


def _current() -> str:
    import main
    return json.dumps(main.app.openapi(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def test_openapi_matches_snapshot():
    current = _current()
    if os.getenv("UPDATE_OPENAPI_SNAPSHOT"):
        SNAPSHOT.write_text(current, encoding="utf-8")
    assert current == SNAPSHOT.read_text(encoding="utf-8"), (
        "OpenAPI contract changed. If intended, regenerate with UPDATE_OPENAPI_SNAPSHOT=1.")
