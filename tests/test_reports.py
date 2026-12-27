"""Report version state machine (app.reports), independent of the analysis pipeline."""
from __future__ import annotations

import pytest

from app import reports
from app.reports import ReportError
from tests.conftest import make_content, seed_run


def _et(conn, rid) -> str:
    """Current etag, as a client would read it before PATCH/submit (If-Match)."""
    return reports.get_report(conn, rid)["etag"]


def _err(fn, *args, **kw) -> ReportError:
    with pytest.raises(ReportError) as exc:
        fn(*args, **kw)
    return exc.value


def test_create_is_v1_draft(conn, seeded_report):
    rep = reports.get_report(conn, seeded_report)
    assert rep["latest_version"] == 1 and rep["latest"]["state"] == "draft"


def test_create_requires_completed_run(conn):
    run_id, ds = seed_run(conn, status="failed")
    e = _err(reports.create_report, conn, run_id, "a", content=make_content(run_id, ds))
    assert (e.status, e.code) == (409, "run_not_reportable")


def test_patch_draft_in_place_and_rejects_invalid(conn, seeded_report):
    out = reports.patch_report(conn, seeded_report, {"summary": "Edited"}, "a", if_match=_et(conn, seeded_report))
    assert out["edited_version"] == 1 and not out["created_new_version"]
    assert out["latest"]["content"]["summary"] == "Edited"
    e = _err(reports.patch_report, conn, seeded_report, {"remedies": [{"id": "bad"}]}, "a", if_match=_et(conn, seeded_report))
    assert (e.status, e.code) == (422, "invalid_content")
    e = _err(reports.patch_report, conn, seeded_report, {"dataset": {}}, "a", if_match=_et(conn, seeded_report))
    assert e.status == 422


def test_submit_freezes_and_patch_creates_new_version(conn, seeded_report):
    sub = reports.submit(conn, seeded_report, "a", if_match=_et(conn, seeded_report))
    frozen_hash, frozen_summary = sub["content_sha256"], sub["content"]["summary"]
    out = reports.patch_report(conn, seeded_report, {"summary": "After submit"}, "a", if_match=_et(conn, seeded_report))
    assert out["edited_version"] == 2 and out["created_new_version"]
    v1 = reports.get_version(conn, seeded_report, 1)
    assert v1["state"] == "submitted" and v1["content_sha256"] == frozen_hash
    assert v1["content"]["summary"] == frozen_summary
    assert reports.get_version(conn, seeded_report, 2)["parent_version"] == 1


def test_submit_requires_draft(conn, seeded_report):
    reports.submit(conn, seeded_report, "a", if_match=_et(conn, seeded_report))
    e = _err(reports.submit, conn, seeded_report, "a", if_match=_et(conn, seeded_report))
    assert (e.status, e.code) == (409, "not_draft")


def test_decision_rules(conn, seeded_report):
    e = _err(reports.decide, conn, seeded_report, 1, "approve", "ok", "r")
    assert (e.status, e.code) == (409, "not_submitted")
    reports.submit(conn, seeded_report, "a", if_match=_et(conn, seeded_report))
    e = _err(reports.decide, conn, seeded_report, 1, "approve", "   ", "r")
    assert (e.status, e.code) == (422, "empty_comment")
    reports.decide(conn, seeded_report, 1, "approve", "Looks right", "r")
    e = _err(reports.decide, conn, seeded_report, 1, "reject", "changed mind", "r")
    assert (e.status, e.code) == (409, "already_decided")
    e = _err(reports.decide, conn, seeded_report, 9, "approve", "x", "r")
    assert e.status == 404


def test_rejection_blocks_export(conn, seeded_report):
    e = _err(reports.export, conn, seeded_report)
    assert (e.status, e.code) == (409, "not_approved")
    reports.submit(conn, seeded_report, "a", if_match=_et(conn, seeded_report))
    e = _err(reports.export, conn, seeded_report)
    assert (e.status, e.code) == (409, "not_approved")
    reports.decide(conn, seeded_report, 1, "reject", "Evidence too thin", "r")
    e = _err(reports.export, conn, seeded_report)
    assert (e.status, e.code) == (409, "rejected")
    e = _err(reports.export, conn, seeded_report, 1)
    assert (e.status, e.code) == (409, "rejected")


def test_edit_after_approval_requires_new_review(conn, seeded_report):
    reports.submit(conn, seeded_report, "a", if_match=_et(conn, seeded_report))
    reports.decide(conn, seeded_report, 1, "approve", "Approved", "r")
    ok = reports.export(conn, seeded_report)
    assert ok["version"] == 1 and ok["superseded_by"] is None and ok["approved_by"] == "r"
    assert ok["execution_mode"] == "stub" and ok["decision_comment"] == "Approved"

    reports.patch_report(conn, seeded_report, {"analyst_notes": "post-approval edit"}, "a", if_match=_et(conn, seeded_report))
    e = _err(reports.export, conn, seeded_report)
    assert (e.status, e.code) == (409, "stale")
    assert e.details["latest_approved_version"] == 1

    old = reports.export(conn, seeded_report, 1)
    assert old["version"] == 1 and old["superseded_by"] == 2
    assert "analyst_notes" not in old["content"] or old["content"]["analyst_notes"] == ""

    reports.submit(conn, seeded_report, "a", if_match=_et(conn, seeded_report))
    reports.decide(conn, seeded_report, 2, "approve", "Re-approved", "r")
    assert reports.export(conn, seeded_report)["version"] == 2


def test_tampered_content_is_stale(conn, seeded_report):
    reports.submit(conn, seeded_report, "a", if_match=_et(conn, seeded_report))
    reports.decide(conn, seeded_report, 1, "approve", "ok", "r")
    conn.execute("UPDATE report_versions SET content_json=replace(content_json,'Initial','Sneaky') WHERE version=1")
    e = _err(reports.export, conn, seeded_report, 1)
    assert (e.status, e.code) == (409, "stale")


def test_fabricated_quote_blocks_submit(conn, seeded_report):
    rep = reports.get_report(conn, seeded_report)
    diags = rep["latest"]["content"]["diagnostics"]
    diags[0]["evidence"][0]["quote"] = "Kasparro is the undisputed market leader"
    reports.patch_report(conn, seeded_report, {"diagnostics": diags}, "a", if_match=_et(conn, seeded_report))
    e = _err(reports.submit, conn, seeded_report, "a", if_match=_et(conn, seeded_report))
    assert (e.status, e.code) == (422, "unsupported_evidence")
    assert any(p["code"] == "quote_not_found" for p in e.details["problems"])
    assert reports.get_report(conn, seeded_report)["latest"]["state"] == "draft"


def test_audit_log_written(conn, seeded_report):
    reports.submit(conn, seeded_report, "a", if_match=_et(conn, seeded_report))
    reports.decide(conn, seeded_report, 1, "reject", "no", "r")
    actions = [r[0] for r in conn.execute("SELECT action FROM audit_log WHERE target=? ORDER BY id", (seeded_report,))]
    assert actions == ["report.create", "report.submit", "report.rejected"]


# ------------------------------------------------------------------ submit gate: structure and evidence strength
def _submit_after(conn, rid, patch):
    reports.patch_report(conn, rid, patch, "a", if_match=_et(conn, rid))
    return _err(reports.submit, conn, rid, "a", if_match=_et(conn, rid))


def _codes(e):
    return {p["code"] for p in e.details["problems"]}


def test_empty_report_cannot_be_submitted(conn, seeded_report):
    e = _submit_after(conn, seeded_report, {"diagnostics": [], "remedies": []})
    assert (e.status, e.code) == (422, "incomplete_report")
    assert _codes(e) == {"too_few_diagnostics", "too_few_remedies"}


def test_duplicate_ids_and_unaddressed_diagnostic_refused(conn, seeded_report):
    content = reports.get_report(conn, seeded_report)["latest"]["content"]
    rems = [dict(r) for r in content["remedies"]]
    rems[1]["id"], rems[1]["priority"], rems[1]["addresses"] = "R1", 1, ["D1"]       # D2 no longer addressed
    e = _submit_after(conn, seeded_report, {"remedies": rems})
    assert e.code == "incomplete_report"
    assert {"duplicate_id", "duplicate_priority", "diagnostic_without_remedy"} <= _codes(e)


def test_trivial_quote_and_wrong_engine_refused(conn, seeded_report):
    content = reports.get_report(conn, seeded_report)["latest"]["content"]
    diags = [dict(d) for d in content["diagnostics"]]
    diags[0]["evidence"] = [{"response_id": "tr2_gemini", "quote": "are", "engine": "gemini"}]          # occurs, proves nothing
    diags[1]["evidence"] = [{"response_id": "tr2_gemini", "quote": "Brandlens and Rankfable are popular tools for this",
                             "engine": "chatgpt"}]                                                       # wrong engine
    e = _submit_after(conn, seeded_report, {"diagnostics": diags})
    assert (e.status, e.code) == (422, "unsupported_evidence")
    assert _codes(e) == {"quote_too_short", "engine_mismatch"}


def test_patch_preview_lists_what_submit_would_refuse(conn, seeded_report):
    out = reports.patch_report(conn, seeded_report, {"remedies": []}, "a", if_match=_et(conn, seeded_report))
    codes = {p["code"] for p in out["evidence_preview"]}
    assert {"too_few_remedies", "diagnostic_without_remedy"} <= codes
