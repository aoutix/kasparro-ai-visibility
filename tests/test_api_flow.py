"""End-to-end over HTTP with the real analysis pipeline in deterministic stub mode."""
from __future__ import annotations

from tests.conftest import A, R, make_payload, needs_pipeline


def _etag_headers(client, rid):
    return {**A, "If-Match": client.get(f"/reports/{rid}", headers=A).headers["ETag"]}


@needs_pipeline
def test_full_flow_stub(client):
    """Import the 150-response synthetic fixture, analyse (stub), report, submit, approve, export."""
    ds = client.post("/datasets", headers=A, json={"name": "flow", "source_kind": "synthetic", "pack_path": "data_synthetic"})
    assert ds.status_code == 201, ds.text
    run = client.post("/analyses", headers=A, json={"dataset_id": ds.json()["id"], "mode": "stub"})
    assert run.status_code == 201, run.text
    run_id = run.json().get("id") or run.json().get("run_id")
    assert client.get(f"/analyses/{run_id}", headers=R).status_code == 200
    res = client.get(f"/analyses/{run_id}/results", headers=A).json()
    assert res["total"] == 150                  # every response accounted for
    rep = client.post("/reports", headers=A, json={"analysis_run_id": run_id})
    assert rep.status_code == 201, rep.text
    rid = rep.json()["id"]
    latest = rep.json()["latest"]["content"]
    assert len(latest["diagnostics"]) == 3 and len(latest["remedies"]) == 3
    sub = client.post(f"/reports/{rid}/submit", headers=_etag_headers(client, rid))
    assert sub.status_code == 200, sub.text
    dec = client.post(f"/reports/{rid}/decision", headers=R, json={"version": 1, "decision": "approve", "comment": "ok"})
    assert dec.status_code == 200
    exp = client.get(f"/reports/{rid}/export", headers=A)
    assert exp.status_code == 200 and exp.json()["execution_mode"] == "stub"
    assert len(exp.json()["content"]["diagnostics"]) == 3


@needs_pipeline
def test_report_with_fewer_than_three_findings_cannot_be_submitted(client):
    """9 tiny responses support only one finding: the draft exists, but submit is refused with the reasons."""
    ds = client.post("/datasets", headers=A, json={"name": "tiny", "source_kind": "inline", **make_payload()}).json()
    run_id = client.post("/analyses", headers=A, json={"dataset_id": ds["id"], "mode": "stub"}).json()["id"]
    rep = client.post("/reports", headers=A, json={"analysis_run_id": run_id}).json()
    assert len(rep["latest"]["content"]["diagnostics"]) < 3
    r = client.post(f"/reports/{rep['id']}/submit", headers=_etag_headers(client, rep["id"]))
    assert r.status_code == 422 and r.json()["error"]["code"] == "incomplete_report"
    codes = {p["code"] for p in r.json()["error"]["details"]["problems"]}
    assert {"too_few_diagnostics", "too_few_remedies"} <= codes
    assert client.get(f"/reports/{rep['id']}", headers=A).json()["latest"]["state"] == "draft"


@needs_pipeline
def test_reviewer_cannot_run_analysis(client):
    ds = client.post("/datasets", headers=A, json={"name": "flow", "source_kind": "inline", **make_payload()}).json()
    r = client.post("/analyses", headers=R, json={"dataset_id": ds["id"]})
    assert r.status_code == 403
