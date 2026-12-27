"""Authentication and role enforcement through the HTTP API."""
from __future__ import annotations

from tests.conftest import A, R, make_payload


def test_health_needs_no_auth(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["db"] == "ok" and r.json()["schema_version"] == "1" and r.json()["llm_mode"] == "stub"


def test_missing_and_unknown_token_401(client):
    r = client.get("/datasets/ds_x")
    assert r.status_code == 401 and r.json()["error"]["code"] == "unauthorized"
    r = client.get("/datasets/ds_x", headers={"Authorization": "Bearer nope"})
    assert r.status_code == 401
    r = client.get("/datasets/ds_x", headers={"Authorization": "Basic abc"})
    assert r.status_code == 401


def test_reviewer_cannot_import(client):
    r = client.post("/datasets", headers=R, json={"name": "x", "source_kind": "inline", **make_payload()})
    assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden"


def test_body_role_field_is_rejected(client):
    r = client.post("/datasets", headers=A, json={"name": "x", "source_kind": "inline", "role": "reviewer", **make_payload()})
    assert r.status_code == 422 and r.json()["error"]["code"] == "validation_error"


def test_unknown_route_structured_404(client):
    r = client.get("/nope", headers=A)
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"


def test_server_refuses_public_placeholder_tokens(tmp_path):
    import pytest
    from app.config import load_settings
    from app.main import create_app
    base = {"DATABASE_PATH": str(tmp_path / "t.db"), "LLM_MODE": "stub"}
    with pytest.raises(RuntimeError, match="placeholder tokens"):
        create_app(load_settings(env=base))
    s = load_settings(env={**base, "ALLOW_DEV_TOKENS": "true"})
    from fastapi.testclient import TestClient
    assert TestClient(create_app(s)).get("/health").json()["dev_tokens"] is True
