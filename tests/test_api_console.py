"""Read-only endpoints used by the review console (GET /, /me, list endpoints, /responses/{id})."""
from __future__ import annotations

from tests.conftest import A, R, make_payload, needs_pipeline


def test_console_page_is_served(client):
    r = client.get("/")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert client.get("/static/app.js").status_code == 200


def test_me_reports_role_from_token_only(client):
    assert client.get("/me", headers=A).json() == {"name": "ana@test", "role": "analyst"}
    assert client.get("/me", headers=R).json() == {"name": "rev@test", "role": "reviewer"}
    assert client.get("/me").status_code == 401


def test_list_endpoints_need_a_token(client):
    for path in ("/datasets", "/analyses", "/reports", "/responses/x"):
        assert client.get(path).status_code == 401, path


def test_response_detail_and_404(client):
    ds = client.post("/datasets", headers=A, json={"name": "c", "source_kind": "inline", **make_payload("c")})
    assert ds.status_code == 201, ds.text
    body = client.get("/responses/cr1_chatgpt", headers=R).json()
    assert body["engine"] == "chatgpt" and body["prompt_id"] == "cp1"
    assert body["prompt_text"].startswith("best AI visibility")
    assert body["model"] is None                       # "unknown" in the source stays unknown
    assert len(body["citations"]) == 1
    assert client.get("/responses/nope", headers=A).json()["error"]["code"] == "not_found"
    assert [d["id"] for d in client.get("/datasets", headers=A).json()["items"]] == [ds.json()["id"]]


@needs_pipeline
def test_lists_and_results_carry_engine(client):
    ds = client.post("/datasets", headers=A, json={"name": "c", "source_kind": "inline", **make_payload("c")}).json()
    run = client.post("/analyses", headers=A, json={"dataset_id": ds["id"], "mode": "stub"}).json()
    runs = client.get(f"/analyses?dataset_id={ds['id']}", headers=R).json()["items"]
    assert [x["id"] for x in runs] == [run["id"]] and runs[0]["counts"]["eligible"] == 9
    items = client.get(f"/analyses/{run['id']}/results", headers=A).json()["items"]
    assert {i["engine"] for i in items} == {"chatgpt", "gemini", "google_ai_mode"}
    rep = client.post("/reports", headers=A, json={"analysis_run_id": run["id"]}).json()
    listed = client.get("/reports", headers=R).json()["items"]
    assert listed[0]["id"] == rep["id"] and listed[0]["latest_state"] == "draft"
    assert listed[0]["latest_version"] == 1 and listed[0]["latest_approved_version"] is None
