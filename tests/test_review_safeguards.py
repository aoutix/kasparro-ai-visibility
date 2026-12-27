"""Review-workflow safeguards: optimistic concurrency (If-Match), approval expiry, method-version lapse,
and background analysis runs."""
from __future__ import annotations

import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app import reports
from app.db import connect, dumps, new_id, now_iso
from app.main import create_app
from app.reports import ReportError
from tests.conftest import A, R, make_content, make_payload, needs_pipeline, seed_run


def _code(r):
    return r.json()["error"]["code"]


@pytest.fixture
def rid(client, conn):
    run_id, ds = seed_run(conn)
    return reports.create_report(conn, run_id, "ana@test", content=make_content(run_id, ds))["id"]


def _etag(client, rid):
    r = client.get(f"/reports/{rid}", headers=A)
    assert r.status_code == 200 and r.headers["ETag"] == f'"{r.json()["etag"]}"'
    return r.headers["ETag"]


def _approve_v1(client, rid):
    assert client.post(f"/reports/{rid}/submit", headers={**A, "If-Match": _etag(client, rid)}).status_code == 200
    r = client.post(f"/reports/{rid}/decision", headers=R, json={"version": 1, "decision": "approve", "comment": "ok"})
    assert r.status_code == 200


# ------------------------------------------------------------------ optimistic concurrency
def test_patch_and_submit_require_if_match(client, rid):
    r = client.patch(f"/reports/{rid}", headers=A, json={"summary": "x"})
    assert r.status_code == 428 and _code(r) == "precondition_required"
    assert r.json()["error"]["details"]["current_etag"]
    r = client.post(f"/reports/{rid}/submit", headers=A)
    assert r.status_code == 428 and _code(r) == "precondition_required"
    assert client.get(f"/reports/{rid}", headers=A).json()["latest"]["content"]["summary"] == "Initial summary"   # nothing changed


def test_two_analysts_editing_the_same_draft(client, rid):
    seen = _etag(client, rid)                                  # both analysts read the same version
    first = client.patch(f"/reports/{rid}", headers={**A, "If-Match": seen}, json={"summary": "first edit"})
    assert first.status_code == 200 and first.headers["ETag"] != seen
    second = client.patch(f"/reports/{rid}", headers={**A, "If-Match": seen}, json={"summary": "second edit"})
    assert second.status_code == 412 and _code(second) == "precondition_failed"
    assert second.json()["error"]["details"]["current_etag"] == first.json()["etag"]
    assert client.get(f"/reports/{rid}", headers=A).json()["latest"]["content"]["summary"] == "first edit"   # not overwritten


def test_submit_with_stale_etag_is_refused(client, rid):
    seen = _etag(client, rid)
    assert client.patch(f"/reports/{rid}", headers={**A, "If-Match": seen}, json={"summary": "changed"}).status_code == 200
    r = client.post(f"/reports/{rid}/submit", headers={**A, "If-Match": seen})   # would freeze content not seen
    assert r.status_code == 412
    assert client.get(f"/reports/{rid}", headers=A).json()["latest"]["state"] == "draft"


def test_etag_changes_when_a_new_version_is_created(client, rid):
    _approve_v1(client, rid)
    v1_tag = _etag(client, rid)
    r = client.patch(f"/reports/{rid}", headers={**A, "If-Match": v1_tag}, json={"analyst_notes": "post-approval"})
    assert r.status_code == 200 and r.json()["created_new_version"] and r.json()["etag"].startswith("2-")
    r = client.patch(f"/reports/{rid}", headers={**A, "If-Match": v1_tag}, json={"analyst_notes": "again"})
    assert r.status_code == 412


def test_second_decision_on_a_version_is_refused(client, rid):
    _approve_v1(client, rid)
    r = client.post(f"/reports/{rid}/decision", headers=R, json={"version": 1, "decision": "reject", "comment": "late"})
    assert r.status_code == 409 and _code(r) == "already_decided"


# ------------------------------------------------------------------ approval expiry and method-version lapse
def test_approval_expires_after_max_age(conn, seeded_report):
    et = reports.get_report(conn, seeded_report)["etag"]
    reports.submit(conn, seeded_report, "a", if_match=et)
    reports.decide(conn, seeded_report, 1, "approve", "ok", "r")
    approved_at = datetime.fromisoformat(
        reports.get_version(conn, seeded_report, 1)["decision"]["decided_at"].replace("Z", "+00:00"))
    ok = reports.export(conn, seeded_report, max_age_days=30, now=approved_at + timedelta(days=29, hours=23))
    assert ok["version"] == 1
    with pytest.raises(ReportError) as e:
        reports.export(conn, seeded_report, max_age_days=30, now=approved_at + timedelta(days=30))
    assert (e.value.status, e.value.code) == (409, "approval_expired")
    assert e.value.details["max_age_days"] == 30
    with pytest.raises(ReportError) as e:                       # explicit ?version=N is held to the same rule
        reports.export(conn, seeded_report, version=1, max_age_days=30, now=approved_at + timedelta(days=31))
    assert e.value.code == "approval_expired"


def test_api_export_uses_configured_max_age(settings, conn):
    client = TestClient(create_app(replace(settings, approval_max_age_days=0)), raise_server_exceptions=False)
    run_id, ds = seed_run(conn)
    rid = reports.create_report(conn, run_id, "ana@test", content=make_content(run_id, ds))["id"]
    _approve_v1(client, rid)
    r = client.get(f"/reports/{rid}/export", headers=A)
    assert r.status_code == 409 and _code(r) == "approval_expired"


def test_approval_lapses_when_method_version_changed(conn):
    run_id, ds = seed_run(conn)
    content = make_content(run_id, ds)
    content["execution"]["classifier_prompt_version"] = "classify-v1"     # computed with an older classifier
    rid = reports.create_report(conn, run_id, "ana@test", content=content)["id"]
    reports.submit(conn, rid, "a", if_match=reports.get_report(conn, rid)["etag"])
    reports.decide(conn, rid, 1, "approve", "ok", "r")
    with pytest.raises(ReportError) as e:
        reports.export(conn, rid)
    assert (e.value.status, e.value.code) == (409, "approval_outdated")
    changed = e.value.details["changed"]
    assert list(changed) == ["classifier_prompt_version"] and changed["classifier_prompt_version"]["approved_with"] == "classify-v1"


# ------------------------------------------------------------------ background runs
@needs_pipeline
def test_background_analysis_returns_202_and_completes(client):
    ds = client.post("/datasets", headers=A, json={"name": "bg", "source_kind": "inline", **make_payload()}).json()
    r = client.post("/analyses", headers=A, json={"dataset_id": ds["id"], "mode": "stub", "background": True})
    assert r.status_code == 202, r.text
    run_id = r.json().get("id") or r.json().get("run_id")
    assert r.json()["status"] in ("running", "completed", "completed_with_errors")
    deadline = time.monotonic() + 30
    status = None
    while time.monotonic() < deadline:
        status = client.get(f"/analyses/{run_id}", headers=A).json()["status"]
        if status != "running":
            break
        time.sleep(0.05)
    assert status in ("completed", "completed_with_errors")
    assert client.get(f"/analyses/{run_id}/results", headers=A).json()["total"] == 9


@needs_pipeline
def test_interrupted_runs_are_failed_at_startup(settings, conn):
    ds = connect(settings.database_path)
    from app.ingest import import_dataset
    imp = import_dataset(ds, name="x", source_kind="inline", created_by="ana@test", inline=make_payload("i"))
    run_id = new_id("run")
    ds.execute("INSERT INTO analysis_runs (id,dataset_id,status,execution_mode,classifier_prompt_version,"
               "synthesis_prompt_version,scoring_version,category_version,config_json,created_by,started_at)"
               " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
               (run_id, imp["dataset_id"], "running", "stub", "classify-v3", "synthesize-v1", "vis-v1", "cat-v2",
                dumps({}), "ana@test", now_iso()))
    ds.close()
    client = TestClient(create_app(settings), raise_server_exceptions=False)   # "restart"
    run = client.get(f"/analyses/{run_id}", headers=A).json()
    assert run["status"] == "failed" and "interrupted" in (run.get("error") or "")


@needs_pipeline
def test_background_needs_a_file_database(settings):
    client = TestClient(create_app(replace(settings, database_path=":memory:")), raise_server_exceptions=False)
    r = client.post("/analyses", headers=A, json={"dataset_id": "ds_x", "background": True})
    assert r.status_code == 422 and _code(r) == "background_unavailable"   # refused before any lookup or thread


@needs_pipeline
def test_crash_inside_a_sync_run_marks_it_failed(client, monkeypatch):
    from app.analysis import pipeline
    ds = client.post("/datasets", headers=A, json={"name": "c", "source_kind": "inline", **make_payload("c")}).json()

    def boom(*a, **k):
        raise RuntimeError("database is locked")
    monkeypatch.setattr(pipeline, "execute_run", boom)
    r = client.post("/analyses", headers=A, json={"dataset_id": ds["id"], "mode": "stub"})
    assert r.status_code == 500 and r.json()["error"]["code"] == "analysis_failed"
    run = client.get(f"/analyses/{r.json()['error']['details']['run_id']}", headers=A).json()
    assert run["status"] == "failed" and "database is locked" in run["error"]


def test_weak_etag_prefix_is_accepted(client, rid):
    r = client.patch(f"/reports/{rid}", headers={**A, "If-Match": "W/" + _etag(client, rid)}, json={"summary": "weak"})
    assert r.status_code == 200
