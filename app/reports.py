"""Report version state machine. Pure functions over a sqlite connection.

States per version: draft -> submitted -> approved | rejected.

* create_report: v1 `draft` from an analysis run's generated content.
* patch_report: if the latest version is a `draft`, it is edited in place. If the latest is
  `submitted`, `approved` or `rejected`, the patch creates version N+1 as a new `draft`
  (copy of the latest + patch). Frozen versions are never modified, so "editing" a submitted
  or approved report always requires a fresh review.
* submit: the latest version must be a `draft`; its content is re-validated against the
  ReportContent schema, the structure rule (>= 3 diagnostics and >= 3 remedies, unique ids and
  priorities, every diagnostic addressed: 422 incomplete_report) AND the evidence validator (every
  quote >= 20 characters, verbatim in a response of the run's dataset, from the engine it names:
  422 unsupported_evidence), then frozen with a sha256 of its canonical JSON.
* decide (reviewer): the named version must be `submitted`; a non-empty comment is required;
  the content hash is re-verified and recorded on the decision row.
* export: with no version, the LATEST version must be approved. With ?version=N, that exact
  version must be approved and is labelled `superseded_by` when newer versions exist, so an
  older approval only ever authorises its own immutable content. An approval also lapses
  (409 approval_expired) after APPROVAL_MAX_AGE_DAYS, or (409 approval_outdated) when the
  classifier prompt, scoring or category version of the current code differs from the one the
  approved numbers were computed with: the method changed, so the report needs a new run and review.
* optimistic concurrency: every read returns an `etag` ("<version>-<sha256>") of the latest
  version. PATCH and submit must send it as If-Match: missing -> 428 precondition_required,
  different -> 412 precondition_failed (someone else edited or a new version exists), so two
  analysts cannot silently overwrite each other or submit content they have not seen. A decision
  names its frozen version explicitly, and a second decision on it is 409 already_decided.

Every mutation writes an audit_log row in the same transaction.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone

from pydantic import ValidationError

from app.contracts import CATEGORY_VERSION, CLASSIFIER_PROMPT_VERSION, SCORING_VERSION, ReportContent
from app.db import audit, dumps, new_id, now_iso, sha256_json, transaction

EDITABLE_FIELDS = ("summary", "diagnostics", "remedies", "analyst_notes")
DECISIONS = {"approve": "approved", "reject": "rejected"}
# Method versions an approval is tied to: if the code computes these differently now, the approval lapses.
METHOD_VERSIONS = {"classifier_prompt_version": CLASSIFIER_PROMPT_VERSION, "scoring_version": SCORING_VERSION,
                   "category_version": CATEGORY_VERSION}


class ReportError(Exception):
    def __init__(self, status: int, code: str, message: str, details=None):
        super().__init__(message)
        self.status, self.code, self.message, self.details = status, code, message, details


# ---------------------------------------------------------------------------- helpers
def _validate_content(content: dict) -> dict:
    """Schema-validate and return the normalised dict that is stored and hashed."""
    try:
        return ReportContent.model_validate(content).model_dump(mode="json")
    except ValidationError as exc:
        details = [{"loc": list(e["loc"]), "msg": e["msg"], "type": e["type"]} for e in exc.errors()[:50]]
        raise ReportError(422, "invalid_content", "Report content does not match the report schema", details)


MIN_DIAGNOSTICS = MIN_REMEDIES = 3   # the brief: three evidence-backed diagnostics and three prioritised remedies


def _structure_problems(content: dict) -> list[dict]:
    """What a reviewable report must contain, independent of evidence: >= 3 diagnostics and >= 3 remedies, unique ids
    and priorities, and every diagnostic addressed by at least one remedy."""
    diags, rems = content.get("diagnostics") or [], content.get("remedies") or []
    out = []
    if len(diags) < MIN_DIAGNOSTICS:
        out.append({"path": "diagnostics", "code": "too_few_diagnostics",
                    "message": f"{len(diags)} diagnostics; a report needs at least {MIN_DIAGNOSTICS}"})
    if len(rems) < MIN_REMEDIES:
        out.append({"path": "remedies", "code": "too_few_remedies",
                    "message": f"{len(rems)} remedies; a report needs at least {MIN_REMEDIES}"})
    for name, items, key in (("diagnostics", diags, "id"), ("remedies", rems, "id"), ("remedies", rems, "priority")):
        vals = [x.get(key) for x in items]
        dup = sorted({str(v) for v in vals if vals.count(v) > 1})
        if dup:
            out.append({"path": name, "code": f"duplicate_{key}", "message": f"duplicate {key} in {name}: {dup}"})
    addressed = {a for r in rems for a in (r.get("addresses") or [])}
    for i, d in enumerate(diags):
        if d.get("id") not in addressed:
            out.append({"path": f"diagnostics[{i}]", "code": "diagnostic_without_remedy",
                        "message": f"no remedy addresses diagnostic {d.get('id')!r}"})
    return out


def _evidence_problems(conn: sqlite3.Connection, run_id: str, content: dict) -> list[dict]:
    try:
        from app.analysis.evidence import validate_report_evidence
    except ImportError as exc:  # pragma: no cover - only before integration
        raise ReportError(503, "evidence_validator_unavailable", f"Evidence validator not available: {exc}")
    return validate_report_evidence(conn, run_id, content)


def _report_row(conn, report_id: str):
    row = conn.execute("SELECT * FROM reports WHERE id=?", (report_id,)).fetchone()
    if row is None:
        raise ReportError(404, "not_found", f"Report {report_id!r} not found")
    return row


def _latest(conn, report_id: str):
    return conn.execute("SELECT * FROM report_versions WHERE report_id=? ORDER BY version DESC LIMIT 1",
                        (report_id,)).fetchone()


def _version_row(conn, report_id: str, version: int):
    row = conn.execute("SELECT * FROM report_versions WHERE report_id=? AND version=?", (report_id, version)).fetchone()
    if row is None:
        raise ReportError(404, "version_not_found", f"Report {report_id!r} has no version {version}")
    return row


def etag(row) -> str:
    """Entity tag of one version: changes when a draft is edited (hash) or a new version is created (number)."""
    return f"{row['version']}-{row['content_sha256']}"


def _check_if_match(latest, if_match: str | None) -> None:
    current = etag(latest)
    if if_match is None or not if_match.strip():
        raise ReportError(428, "precondition_required", "Send If-Match with the report's current etag "
                          "(from GET /reports/{id}) so concurrent edits are detected", {"current_etag": current})
    sent = if_match.strip()
    if sent.startswith("W/"):          # a weak validator from a proxy names the same version
        sent = sent[2:]
    if sent.strip('"') != current:
        raise ReportError(412, "precondition_failed", "The report changed since you read it (another edit or a new "
                          "version); re-read it and retry", {"current_etag": current, "latest_version": latest["version"],
                                                              "latest_state": latest["state"]})


def _decisions(conn, report_id: str, version: int) -> list[dict]:
    rows = conn.execute("SELECT * FROM review_decisions WHERE report_id=? AND version=? ORDER BY id",
                        (report_id, version)).fetchall()
    return [{"decision": r["decision"], "actor": r["actor"], "comment": r["comment"],
             "content_sha256": r["content_sha256"], "decided_at": r["decided_at"]} for r in rows]


def _version_summary(conn, row) -> dict:
    decisions = _decisions(conn, row["report_id"], row["version"])
    return {
        "version": row["version"], "state": row["state"], "content_sha256": row["content_sha256"],
        "parent_version": row["parent_version"], "created_by": row["created_by"], "created_at": row["created_at"],
        "updated_at": row["updated_at"], "submitted_by": row["submitted_by"], "submitted_at": row["submitted_at"],
        "decision": decisions[-1] if decisions else None,
    }


def _version_full(conn, row) -> dict:
    return {**_version_summary(conn, row), "content": json.loads(row["content_json"])}


def _insert_version(conn, report_id, version, content, parent, actor) -> None:
    ts = now_iso()
    conn.execute(
        "INSERT INTO report_versions (report_id,version,state,content_json,content_sha256,parent_version,"
        "created_by,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (report_id, version, "draft", dumps(content), sha256_json(content), parent, actor, ts, ts),
    )


# ---------------------------------------------------------------------------- reads
def get_report(conn: sqlite3.Connection, report_id: str) -> dict:
    """Report metadata, every version's state/decision, and the latest version's content."""
    rep = _report_row(conn, report_id)
    rows = conn.execute("SELECT * FROM report_versions WHERE report_id=? ORDER BY version", (report_id,)).fetchall()
    approved = [r["version"] for r in rows if r["state"] == "approved"]
    return {
        "id": rep["id"], "analysis_run_id": rep["analysis_run_id"], "created_by": rep["created_by"],
        "created_at": rep["created_at"], "latest_version": rows[-1]["version"], "etag": etag(rows[-1]),
        "latest_approved_version": approved[-1] if approved else None,
        "versions": [_version_summary(conn, r) for r in rows],
        "latest": _version_full(conn, rows[-1]),
    }


def get_version(conn: sqlite3.Connection, report_id: str, version: int) -> dict:
    _report_row(conn, report_id)
    return _version_full(conn, _version_row(conn, report_id, version))


# ---------------------------------------------------------------------------- mutations
def create_report(conn: sqlite3.Connection, run_id: str, actor: str, content: dict | None = None) -> dict:
    """Create report v1 (draft) from an analysis run. `content` defaults to the pipeline's output."""
    run = conn.execute("SELECT id, status FROM analysis_runs WHERE id=?", (run_id,)).fetchone()
    if run is None:
        raise ReportError(404, "not_found", f"Analysis run {run_id!r} not found")
    if run["status"] not in ("completed", "completed_with_errors"):
        raise ReportError(409, "run_not_reportable", f"Analysis run is '{run['status']}'; a report needs a completed run")
    if content is None:
        from app.analysis.pipeline import build_report_content
        content = build_report_content(conn, run_id)
    content = _validate_content(content)
    if content["analysis_run_id"] != run_id:
        raise ReportError(422, "invalid_content", "Report content belongs to a different analysis run")
    report_id = new_id("rep")
    with transaction(conn):
        conn.execute("INSERT INTO reports (id,analysis_run_id,created_by,created_at) VALUES (?,?,?,?)",
                     (report_id, run_id, actor, now_iso()))
        _insert_version(conn, report_id, 1, content, None, actor)
        audit(conn, actor, "report.create", report_id, {"run_id": run_id, "version": 1})
    return get_report(conn, report_id)


def patch_report(conn: sqlite3.Connection, report_id: str, patch: dict, actor: str, if_match: str | None = None) -> dict:
    """Apply an edit. Lists (diagnostics, remedies) are replaced wholesale, not merged.

    Draft latest -> edited in place. Frozen latest -> new draft version N+1.
    The merged content must still validate as ReportContent (422 otherwise). Evidence is
    only enforced at submit, but current evidence problems are returned as a preview.
    """
    unknown = set(patch) - set(EDITABLE_FIELDS)
    if unknown:
        raise ReportError(422, "validation_error", f"Fields not editable: {sorted(unknown)}", {"editable": EDITABLE_FIELDS})
    if not patch:
        raise ReportError(422, "validation_error", "Patch is empty", {"editable": EDITABLE_FIELDS})
    rep = _report_row(conn, report_id)
    with transaction(conn):
        latest = _latest(conn, report_id)
        _check_if_match(latest, if_match)
        content = _validate_content({**json.loads(latest["content_json"]), **patch})
        if latest["state"] == "draft":
            target = latest["version"]
            conn.execute("UPDATE report_versions SET content_json=?, content_sha256=?, updated_at=? "
                         "WHERE report_id=? AND version=? AND state='draft'",
                         (dumps(content), sha256_json(content), now_iso(), report_id, target))
            action = "report.edit_draft"
        else:
            target = latest["version"] + 1
            _insert_version(conn, report_id, target, content, latest["version"], actor)
            action = "report.new_version"
        audit(conn, actor, action, report_id,
              {"version": target, "fields": sorted(patch), "from_state": latest["state"]})
    result = get_report(conn, report_id)
    result["edited_version"] = target
    result["created_new_version"] = action == "report.new_version"
    result["evidence_preview"] = _safe_preview(conn, rep["analysis_run_id"], content)
    return result


def _safe_preview(conn, run_id, content) -> list[dict] | None:
    """Everything submit would refuse, shown on every edit so the analyst sees it before submitting."""
    try:
        return _structure_problems(content) + _evidence_problems(conn, run_id, content)
    except ReportError:
        return None


def submit(conn: sqlite3.Connection, report_id: str, actor: str, if_match: str | None = None) -> dict:
    """Freeze the latest draft for review. Blocks unsupported evidence (422 unsupported_evidence)."""
    rep = _report_row(conn, report_id)
    with transaction(conn):
        latest = _latest(conn, report_id)
        _check_if_match(latest, if_match)
        if latest["state"] != "draft":
            raise ReportError(409, "not_draft", f"Latest version {latest['version']} is '{latest['state']}'; "
                              "only a draft can be submitted (PATCH to create a new draft)",
                              {"version": latest["version"], "state": latest["state"]})
        content = _validate_content(json.loads(latest["content_json"]))
        structure = _structure_problems(content)
        if structure:
            raise ReportError(422, "incomplete_report", "The report does not meet the submission requirements",
                              {"problems": structure})
        problems = _evidence_problems(conn, rep["analysis_run_id"], content)
        if problems:
            raise ReportError(422, "unsupported_evidence", "Report evidence does not match the analysed responses",
                              {"problems": problems})
        ts = now_iso()
        digest = sha256_json(content)
        conn.execute("UPDATE report_versions SET state='submitted', content_json=?, content_sha256=?, updated_at=?, "
                     "submitted_by=?, submitted_at=? WHERE report_id=? AND version=?",
                     (dumps(content), digest, ts, actor, ts, report_id, latest["version"]))
        audit(conn, actor, "report.submit", report_id, {"version": latest["version"], "content_sha256": digest})
    out = get_version(conn, report_id, latest["version"])
    out["etag"] = etag(_latest(conn, report_id))
    return out


def decide(conn: sqlite3.Connection, report_id: str, version: int, decision: str, comment: str, actor: str) -> dict:
    """Reviewer approves or rejects one submitted version, with a mandatory comment."""
    if decision not in DECISIONS:
        raise ReportError(422, "validation_error", "decision must be 'approve' or 'reject'")
    if not isinstance(comment, str) or not comment.strip():
        raise ReportError(422, "empty_comment", "A non-empty review comment is required")
    _report_row(conn, report_id)
    with transaction(conn):
        row = _version_row(conn, report_id, version)
        if row["state"] != "submitted":
            code = "already_decided" if row["state"] in ("approved", "rejected") else "not_submitted"
            raise ReportError(409, code, f"Version {version} is '{row['state']}'; only a submitted version can be decided",
                              {"version": version, "state": row["state"]})
        _verify_hash(row)
        state = DECISIONS[decision]
        ts = now_iso()
        conn.execute("UPDATE report_versions SET state=?, updated_at=? WHERE report_id=? AND version=?",
                     (state, ts, report_id, version))
        conn.execute("INSERT INTO review_decisions (report_id,version,decision,actor,comment,content_sha256,decided_at)"
                     " VALUES (?,?,?,?,?,?,?)", (report_id, version, state, actor, comment.strip(), row["content_sha256"], ts))
        audit(conn, actor, f"report.{state}", report_id, {"version": version, "comment": comment.strip()})
    return get_version(conn, report_id, version)


def _verify_hash(row) -> None:
    if sha256_json(json.loads(row["content_json"])) != row["content_sha256"]:
        raise ReportError(409, "stale", f"Stored content of version {row['version']} no longer matches its hash",
                          {"version": row["version"]})


# ---------------------------------------------------------------------------- export
def export(conn: sqlite3.Connection, report_id: str, version: int | None = None, actor: str | None = None,
           max_age_days: int = 30, now: datetime | None = None) -> dict:
    """Return the export payload of an approved version, or raise 409 explaining why not."""
    _report_row(conn, report_id)
    latest = _latest(conn, report_id)
    approved_versions = [r["version"] for r in conn.execute(
        "SELECT version FROM report_versions WHERE report_id=? AND state='approved' ORDER BY version", (report_id,))]
    if version is None:
        row = latest
        if row["state"] != "approved":
            _refuse_latest(row, approved_versions)
    else:
        row = _version_row(conn, report_id, version)
        if row["state"] != "approved":
            code = "rejected" if row["state"] == "rejected" else "not_approved"
            raise ReportError(409, code, f"Version {version} is '{row['state']}'; only approved versions can be exported",
                              {"version": version, "state": row["state"], "approved_versions": approved_versions})
    _verify_hash(row)
    approval = next(d for d in reversed(_decisions(conn, report_id, row["version"])) if d["decision"] == "approved")
    if approval["content_sha256"] != row["content_sha256"]:
        raise ReportError(409, "stale", "Approved hash does not match the stored content", {"version": row["version"]})
    content = json.loads(row["content_json"])
    _check_approval_current(row["version"], approval, content, max_age_days, now)
    payload = {
        "report_id": report_id, "version": row["version"], "state": "approved",
        "content_sha256": row["content_sha256"], "approved_by": approval["actor"], "approved_at": approval["decided_at"],
        "decision_comment": approval["comment"],
        "superseded_by": latest["version"] if latest["version"] > row["version"] else None,
        "execution_mode": (content.get("execution") or {}).get("mode"),
        "content": content,
    }
    if actor:
        with transaction(conn):
            audit(conn, actor, "report.export", report_id, {"version": row["version"]})
    return payload


def _parse_ts(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def _check_approval_current(version: int, approval: dict, content: dict, max_age_days: int,
                            now: datetime | None) -> None:
    """An approval authorises export only while it is recent and the method that produced the numbers is unchanged."""
    now = now or datetime.now(timezone.utc)
    approved_at = _parse_ts(approval["decided_at"])
    expires_at = approved_at + timedelta(days=max_age_days)
    if now >= expires_at:
        raise ReportError(409, "approval_expired", f"The approval of version {version} is older than {max_age_days} days; "
                          "re-run the analysis on current data and review again",
                          {"version": version, "approved_at": approval["decided_at"],
                           "expired_at": expires_at.strftime("%Y-%m-%dT%H:%M:%SZ"), "max_age_days": max_age_days})
    execution = content.get("execution") or {}
    changed = {k: {"approved_with": execution.get(k), "current": v} for k, v in METHOD_VERSIONS.items()
               if execution.get(k) != v}
    if changed:
        raise ReportError(409, "approval_outdated", f"Version {version} was computed with a method version the service no "
                          "longer uses; create a new analysis run and review it", {"version": version, "changed": changed})


def _refuse_latest(latest, approved_versions: list[int]) -> None:
    older = approved_versions[-1] if approved_versions else None
    details = {"latest_version": latest["version"], "latest_state": latest["state"], "latest_approved_version": older}
    if older is not None:
        details["hint"] = f"Version {older} is approved; export it explicitly with ?version={older}"
    if latest["state"] == "rejected":
        raise ReportError(409, "rejected", f"Latest version {latest['version']} was rejected", details)
    if older is not None:
        raise ReportError(409, "stale", f"Latest version {latest['version']} is '{latest['state']}' and supersedes "
                          f"approved version {older}; it needs its own review", details)
    raise ReportError(409, "not_approved", f"Latest version {latest['version']} is '{latest['state']}', not approved", details)
