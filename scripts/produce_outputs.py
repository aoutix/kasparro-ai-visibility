"""Produce the submission's analysis output through the real API (in-process TestClient, fresh DB).

    .venv/bin/python -m scripts.produce_outputs [--pack data_synthetic] [--mode replay] [--out outputs/synthetic]

Flow: import pack -> run analysis -> create report -> submit -> reviewer approves -> export. Writes:
  <out>/analysis_output.json   approved export (scores, coverage, 3 diagnostics, 3 remedies, execution labels)
  <out>/response_results.jsonl one row per response (succeeded / failed / skipped with reason)
  <out>/run.json               analysis run summary (mode, versions, counts, usage)
The approval here is SCRIPTED: unless REVIEWER_NAME is set, the reviewer identity is "scripted-approval (produce_outputs.py)"
and the comment says it is not a human review. After reading the report, re-run with your own identity and comment, e.g.
    REVIEWER_NAME="Aditya Das" ... --approval-comment "Reviewed D1-D3 quotes and coverage; approved."
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import PROJECT_ROOT, load_settings
from app.main import create_app


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pack", default="data_synthetic")
    ap.add_argument("--mode", default="replay")
    ap.add_argument("--source-kind", default=None)
    ap.add_argument("--out", default="outputs/synthetic")
    ap.add_argument("--analyst-notes", default=None, help="text file added to the draft by the analyst (PATCH) before submit")
    ap.add_argument("--approval-comment", default=None)
    a = ap.parse_args(argv)
    out = PROJECT_ROOT / a.out
    out.mkdir(parents=True, exist_ok=True)
    db = out / "outputs.db"
    db.unlink(missing_ok=True)
    import os
    env = dict(os.environ)
    env.update({"DATABASE_PATH": str(db)})
    env.setdefault("ALLOW_DEV_TOKENS", "true")      # in-process TestClient only: nothing listens on a network port
    env.setdefault("REVIEWER_NAME", "scripted-approval (produce_outputs.py)")
    s = load_settings(env=env)
    # identities come from configuration (.env or defaults), exactly as the server uses them
    tok = {i.role: t for t, i in s.tokens.items()}
    A, R = {"Authorization": f"Bearer {tok['analyst']}"}, {"Authorization": f"Bearer {tok['reviewer']}"}
    kind = a.source_kind or ("synthetic" if "synthetic" in a.pack else "real_pack")
    with TestClient(create_app(s)) as c:
        def ok(r, code):
            assert r.status_code == code, f"{r.request.method} {r.request.url} -> {r.status_code}: {r.text[:500]}"
            return r.json()

        def _etag(client, report_id):
            """Current etag, read as any client must before PATCH/submit (If-Match)."""
            return ok(client.get(f"/reports/{report_id}", headers=A), 200)["etag"]
        ds = ok(c.post("/datasets", headers=A, json={"name": a.pack, "source_kind": kind, "pack_path": a.pack}), 201)
        run = ok(c.post("/analyses", headers=A, json={"dataset_id": ds["id"], "mode": a.mode}), 201)
        run_id = run.get("id") or run["run_id"]
        rep = ok(c.post("/reports", headers=A, json={"analysis_run_id": run_id}), 201)
        if a.analyst_notes:
            notes = (PROJECT_ROOT / a.analyst_notes).read_text()
            ok(c.patch(f"/reports/{rep['id']}", headers={**A, "If-Match": _etag(c, rep["id"])},
                       json={"analyst_notes": notes}), 200)
        ok(c.post(f"/reports/{rep['id']}/submit", headers={**A, "If-Match": _etag(c, rep["id"])}), 200)
        ok(c.post(f"/reports/{rep['id']}/decision", headers=R,
                  json={"version": 1, "decision": "approve",
                        "comment": a.approval_comment or ("Scripted approval by scripts/produce_outputs.py for the submission run; "
                                                            "not a human review. The candidate reviews the report "
                                                            "before sending it.")}), 200)
        export = ok(c.get(f"/reports/{rep['id']}/export", headers=A), 200)
        results, off = [], 0
        while True:
            page = ok(c.get(f"/analyses/{run_id}/results", headers=A, params={"limit": 500, "offset": off}), 200)
            items = page.get("items") or page.get("results") or []
            results += items
            if len(items) < 500:
                break
            off += 500
    (out / "analysis_output.json").write_text(json.dumps(export, indent=1, ensure_ascii=False))
    (out / "run.json").write_text(json.dumps(run, indent=1, ensure_ascii=False))
    with (out / "response_results.jsonl").open("w") as fh:
        for r in results:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"dataset={ds['id']} run={run_id} status={run.get('status')} counts={run.get('counts')} results={len(results)}")
    print(f"wrote {out}/analysis_output.json, run.json, response_results.jsonl")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
