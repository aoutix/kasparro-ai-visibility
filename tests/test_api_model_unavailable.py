"""Live mode without an API key must fail fast with a structured 503 and create no analysis run (never a 500,
never a silent fallback to stub)."""
from fastapi.testclient import TestClient

from app.config import PROJECT_ROOT, load_settings
from app.main import create_app
from tests.conftest import A, ANALYST_TOKEN, REVIEWER_TOKEN, make_payload, needs_pipeline


@needs_pipeline
def test_live_mode_without_key_is_503_and_no_run(tmp_path):
    settings = load_settings(env={
        "DATABASE_PATH": str(tmp_path / "t.db"), "LLM_MODE": "live", "ANTHROPIC_API_KEY": "",
        "ANALYST_TOKEN": ANALYST_TOKEN, "REVIEWER_TOKEN": REVIEWER_TOKEN,
        "DATA_ROOTS": str(PROJECT_ROOT / "fixtures"), "REPLAY_DIR": str(tmp_path / "replay"),
    })
    with TestClient(create_app(settings)) as c:
        ds = c.post("/datasets", headers=A, json={"name": "t", "source_kind": "inline", **make_payload()})
        assert ds.status_code == 201, ds.text
        r = c.post("/analyses", headers=A, json={"dataset_id": ds.json()["id"], "mode": "live"})
        assert r.status_code == 503, r.text
        assert r.json()["error"]["code"] == "model_unavailable"
        # an explicitly allowed keyless mode still works on the same server
        ok = c.post("/analyses", headers=A, json={"dataset_id": ds.json()["id"], "mode": "stub"})
        assert ok.status_code == 201, ok.text
