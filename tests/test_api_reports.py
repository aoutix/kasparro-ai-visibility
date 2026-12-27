"""Review workflow over HTTP: roles, freezing, rejection, edit-after-approval, versioned export.

The report is seeded directly (pipeline-independent); every transition then goes through the API.
"""
from __future__ import annotations

import pytest

from app import reports
from tests.conftest import A, R, make_content, seed_run


@pytest.fixture
def rid(client, conn):
    run_id, ds = seed_run(conn)
    return reports.create_report(conn, run_id, "ana@test", content=make_content(run_id, ds))["id"]


def _code(r):
    return r.json()["error"]["code"]


def _am(client, rid) -> dict:
    """Analyst headers plus If-Match with the report's current etag (read first, as a client must)."""
    r = client.get(f"/reports/{rid}", headers=A)
    assert r.headers["ETag"] == f'"{r.json()["etag"]}"'
    return {**A, "If-Match": r.headers["ETag"]}


def _submit(client, rid):
    return client.post(f"/reports/{rid}/submit", headers=_am(client, rid))


def _decide(client, rid, version, decision, comment="ok", headers=R):
    return client.post(f"/reports/{rid}/decision", headers=headers,
                       json={"version": version, "decision": decision, "comment": comment})


def test_wrong_roles(client, rid):
    assert client.patch(f"/reports/{rid}", headers=R, json={"summary": "x"}).status_code == 403
    assert client.post(f"/reports/{rid}/submit", headers=R).status_code == 403
    assert _submit(client, rid).status_code == 200
    r = _decide(client, rid, 1, "approve", headers=A)
    assert r.status_code == 403 and _code(r) == "forbidden"
    assert client.post(f"/reports/{rid}/submit").status_code == 401
    assert client.get(f"/reports/{rid}", headers=A).json()["latest"]["state"] == "submitted"


def test_body_role_or_actor_cannot_escalate(client, rid):
    before = client.get(f"/reports/{rid}", headers=A).json()
    r = client.patch(f"/reports/{rid}", headers=_am(client, rid), json={"summary": "x", "role": "reviewer"})
    assert r.status_code == 422 and _code(r) == "validation_error"
    _submit(client, rid)
    r = client.post(f"/reports/{rid}/decision", headers=A,
                    json={"version": 1, "decision": "approve", "comment": "ok", "role": "reviewer"})
    assert r.status_code == 403 and _code(r) == "forbidden"          # the token decides the role, not the body
    r = _decide(client, rid, 1, "approve")  # reviewer, but with extra actor field
    r2 = client.post(f"/reports/{rid}/decision", headers=R,
                     json={"version": 1, "decision": "approve", "comment": "ok", "actor": "someone"})
    assert r.status_code == 200
    assert r2.status_code == 422 and _code(r2) == "validation_error"  # unknown body field 'actor' is rejected
    after = client.get(f"/reports/{rid}", headers=A).json()
    assert after["latest"]["content"] == before["latest"]["content"]
    assert after["versions"][0]["decision"]["actor"] == "rev@test"


def test_submit_freezes_version(client, rid):
    v1 = _submit(client, rid).json()
    r = client.patch(f"/reports/{rid}", headers=_am(client, rid), json={"summary": "changed after submit"})
    assert r.status_code == 200 and r.json()["edited_version"] == 2
    still = client.get(f"/reports/{rid}/versions/1", headers=A).json()
    assert still["state"] == "submitted" and still["content"] == v1["content"]
    assert still["content_sha256"] == v1["content_sha256"]


def test_decision_conflicts_and_empty_comment(client, rid):
    r = _decide(client, rid, 1, "approve")
    assert r.status_code == 409 and _code(r) == "not_submitted"
    _submit(client, rid)
    r = _decide(client, rid, 1, "approve", comment="  ")
    assert r.status_code == 422 and _code(r) == "empty_comment"
    assert _decide(client, rid, 1, "reject", comment="thin").status_code == 200
    r = _decide(client, rid, 1, "approve")
    assert r.status_code == 409 and _code(r) == "already_decided"


def test_rejection_blocks_export(client, rid):
    _submit(client, rid)
    assert _decide(client, rid, 1, "reject", "Evidence does not support D1").status_code == 200
    r = client.get(f"/reports/{rid}/export", headers=A)
    assert r.status_code == 409 and _code(r) == "rejected"
    r = client.get(f"/reports/{rid}/export?version=1", headers=R)
    assert r.status_code == 409


def test_edit_after_approval_and_versioned_export(client, rid):
    _submit(client, rid)
    _decide(client, rid, 1, "approve", "Approved v1")
    ok = client.get(f"/reports/{rid}/export", headers=A)
    assert ok.status_code == 200
    body = ok.json()
    assert body["version"] == 1 and body["state"] == "approved" and body["superseded_by"] is None
    assert body["approved_by"] == "rev@test" and body["execution_mode"] == "stub"

    r = client.patch(f"/reports/{rid}", headers=_am(client, rid), json={"summary": "post-approval edit"})
    assert r.json()["edited_version"] == 2 and r.json()["latest"]["state"] == "draft"
    latest = client.get(f"/reports/{rid}/export", headers=A)
    assert latest.status_code == 409 and _code(latest) == "stale"
    older = client.get(f"/reports/{rid}/export?version=1", headers=A)
    assert older.status_code == 200 and older.json()["superseded_by"] == 2
    assert older.json()["content"]["summary"] == "Initial summary"

    _submit(client, rid)
    assert client.get(f"/reports/{rid}/export", headers=A).status_code == 409
    _decide(client, rid, 2, "approve", "Approved v2")
    final = client.get(f"/reports/{rid}/export", headers=A).json()
    assert final["version"] == 2 and final["content"]["summary"] == "post-approval edit"


def test_fabricated_quote_blocks_submit(client, rid):
    diags = client.get(f"/reports/{rid}", headers=A).json()["latest"]["content"]["diagnostics"]
    diags[0]["evidence"][0]["quote"] = "Kasparro guarantees first-page rankings"
    assert client.patch(f"/reports/{rid}", headers=_am(client, rid), json={"diagnostics": diags}).status_code == 200
    r = _submit(client, rid)
    assert r.status_code == 422 and _code(r) == "unsupported_evidence"
    assert client.get(f"/reports/{rid}", headers=A).json()["latest"]["state"] == "draft"


def test_invalid_patch_content_422(client, rid):
    r = client.patch(f"/reports/{rid}", headers=_am(client, rid), json={"remedies": [{"id": "R1"}]})
    assert r.status_code == 422 and _code(r) == "invalid_content"
    r = client.patch(f"/reports/{rid}", headers=_am(client, rid), json={"scores": {}})
    assert r.status_code == 422


def test_missing_report_404(client):
    r = client.get("/reports/rep_missing", headers=A)
    assert r.status_code == 404 and _code(r) == "not_found"
