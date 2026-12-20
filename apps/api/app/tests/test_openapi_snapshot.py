"""docs/openapi.json is committed so the web app can generate types from it
without booting the API. Fail if it drifts from the live app."""

from __future__ import annotations

import json
from pathlib import Path

from app.main import create_app

SNAPSHOT = Path(__file__).resolve().parents[2] / "docs" / "openapi.json"


def test_committed_openapi_matches_the_app(app_env):
    live = create_app().openapi()
    committed = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    assert committed == json.loads(json.dumps(live)), (
        "docs/openapi.json is stale. Run `python scripts/generate_openapi.py` "
        "and commit it (then `npm run gen:api` in apps/web)."
    )
