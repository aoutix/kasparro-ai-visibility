"""Analysis run orchestration: bounded, synchronous, one result row per response.

run_analysis(conn, dataset_id=..., settings=..., created_by=...) -> run_id
  1. resolve the adapter (replay | stub | live | local); a fresh CallBudget per run
  2. insert analysis_runs (status 'running') with config_json (bounds, weights, versions, prompt hashes; no secrets)
  3. for every response linked to the dataset (sorted by response_id): classify inside try/except; an unexpected
     exception becomes status 'failed', reason 'internal_error:<ExcType>' - one bad record never aborts the run
  4. aggregates -> diagnostics/remedies -> ReportContent (validated) -> analysis_runs.report_content_json
  5. status: completed (no failures) | completed_with_errors (some failed) | failed (nothing succeeded)

Limits: everything runs in the request thread; worst case is (#responses + 1) model calls, each bounded by
LLM_TIMEOUT_S x (1 + LLM_MAX_RETRIES) plus backoff, and capped by LLM_MAX_CALLS_PER_RUN.
"""
from __future__ import annotations

import json
import logging
import time
import traceback

from app.analysis import aggregate, diagnostics, scoring
from app.analysis.categories import CATEGORY_RULES
from app.analysis.classify import CLASSIFY_PROMPT_NAME, classify_response, prompt_sha
from app.analysis.domains import DOMAIN_CLASSES_VERSION
from app.analysis.llm import CallBudget, make_adapter
from app.contracts import (CATEGORY_VERSION, CLASSIFIER_PROMPT_VERSION, REPORT_SCHEMA_VERSION, SCORING_VERSION,
                           SYNTHESIS_PROMPT_VERSION, ReportContent)
from app.db import connect, dumps, new_id, now_iso

log = logging.getLogger("kasparro.pipeline")

SYNTHETIC_WARNING = "SYNTHETIC DATA: results describe a generated test pack, not Kasparro's real AI visibility."


def _loads(s, default=None):
    return default if s is None else json.loads(s)


def _commit(conn):
    if conn.in_transaction:
        conn.commit()


def _load_dataset(conn, dataset_id):
    ds = conn.execute("SELECT * FROM datasets WHERE id = ?", (dataset_id,)).fetchone()
    if ds is None:
        raise LookupError(f"dataset {dataset_id!r} not found")
    responses = [dict(r) for r in conn.execute(
        "SELECT r.* FROM dataset_responses dr JOIN responses r ON r.response_id = dr.response_id "
        "WHERE dr.dataset_id = ? ORDER BY r.response_id", (dataset_id,))]
    prompts = {r["prompt_id"]: dict(r) for r in conn.execute(
        "SELECT p.* FROM prompts p WHERE p.prompt_id IN (SELECT DISTINCT r.prompt_id FROM dataset_responses dr "
        "JOIN responses r ON r.response_id = dr.response_id WHERE dr.dataset_id = ?)", (dataset_id,))}
    cits: dict[str, list[dict]] = {}
    for c in conn.execute(
            "SELECT c.* FROM dataset_citations dc JOIN citations c ON c.citation_key = dc.citation_key "
            "WHERE dc.dataset_id = ? ORDER BY c.response_id, c.position, c.citation_key", (dataset_id,)):
        cits.setdefault(c["response_id"], []).append(dict(c))
    return dict(ds), responses, prompts, cits


def _is_synthetic(ds, responses) -> bool:
    if ds.get("source_kind") == "synthetic":
        return True
    for r in responses:
        try:
            if json.loads(r.get("raw_json") or "{}").get("synthetic") is True:
                return True
        except ValueError:
            continue
    return False


def _config(settings, adapter) -> dict:
    return {
        "execution_mode": adapter.mode,
        "provider": adapter.provider,
        "model": adapter.model,
        "replay_namespace": getattr(adapter, "namespace", None),
        "bounds": {"llm_timeout_s": settings.llm_timeout_s, "llm_max_retries": settings.llm_max_retries,
                   "llm_max_calls_per_run": settings.llm_max_calls_per_run,
                   "llm_max_output_tokens": settings.llm_max_output_tokens,
                   "llm_max_input_chars": settings.llm_max_input_chars, "temperature": 0},
        "scoring": scoring.scoring_config(),
        "versions": {"classifier_prompt": CLASSIFIER_PROMPT_VERSION, "synthesis_prompt": SYNTHESIS_PROMPT_VERSION,
                     "scoring": SCORING_VERSION, "category": CATEGORY_VERSION, "report_schema": REPORT_SCHEMA_VERSION},
        "prompt_sha256_16": {CLASSIFY_PROMPT_NAME: prompt_sha(CLASSIFY_PROMPT_NAME), "synthesize_v1": prompt_sha("synthesize_v1")},
        "domain_classes_version": DOMAIN_CLASSES_VERSION,
        "policies": {"skip_llm_when_not_mentioned": True, "mention_detection": "deterministic rules",
                     "evidence": "verbatim (whitespace/case/markdown-normalised) or dropped",
                     "unsupported_label": "set false + flag", "contradiction": "set false + flag"},
        "category_rules": [[c, p] for c, p in CATEGORY_RULES],
    }


def _insert_result(conn, r: dict) -> None:
    conn.execute(
        "INSERT INTO response_results (run_id, response_id, status, reason, prompt_category, labels_json, position, "
        "competitors_json, citations_json, components_json, score, evidence_json, flags_json, rule_labels_json, trace_json) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (r["run_id"], r["response_id"], r["status"], r.get("reason"), r.get("prompt_category"),
         dumps(r["labels"]) if r.get("labels") is not None else None, r.get("position"),
         dumps(r.get("competitors") or []), dumps(r.get("citations") or {}),
         dumps(r["components"]) if r.get("components") is not None else None, r.get("score"),
         dumps(r.get("evidence") or []), dumps(r.get("flags") or []),
         dumps(r["rule_labels"]) if r.get("rule_labels") is not None else None, dumps(r["trace"])))


def run_analysis(conn, *, dataset_id: str, settings, created_by: str, mode: str | None = None, adapter=None) -> str:
    """Create and execute a run in the calling thread (the API default)."""
    run_id, adapter = start_run(conn, dataset_id=dataset_id, settings=settings, created_by=created_by, mode=mode,
                                adapter=adapter)
    execute_run(conn, run_id=run_id, dataset_id=dataset_id, settings=settings, adapter=adapter)
    return run_id


def start_run(conn, *, dataset_id: str, settings, created_by: str, mode: str | None = None, adapter=None):
    """Write the run row (status 'running') and return (run_id, adapter). Adapter construction happens first,
    so a misconfigured adapter (e.g. live mode without a key) raises LLMError before any row is written."""
    if adapter is None:
        adapter = make_adapter(settings, mode)
    adapter.budget = CallBudget(settings.llm_max_calls_per_run)
    run_id = new_id("run")
    cfg = _config(settings, adapter)
    conn.execute(
        "INSERT INTO analysis_runs (id, dataset_id, status, execution_mode, llm_provider, llm_model, classifier_prompt_version, "
        "synthesis_prompt_version, scoring_version, category_version, config_json, created_by, started_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (run_id, dataset_id, "running", adapter.mode, adapter.provider, adapter.model, CLASSIFIER_PROMPT_VERSION,
         SYNTHESIS_PROMPT_VERSION, SCORING_VERSION, CATEGORY_VERSION, dumps(cfg), created_by, now_iso()))
    _commit(conn)
    return run_id, adapter


def execute_run(conn, *, run_id: str, dataset_id: str, settings, adapter) -> None:
    """Classify every response, aggregate, build the report content and close the run row."""
    ds, responses, prompts, cits = _load_dataset(conn, dataset_id)
    t0 = time.monotonic()
    results: list[dict] = []
    for resp in responses:
        try:
            r = classify_response(run_id=run_id, response=resp, prompt=prompts.get(resp["prompt_id"]),
                                  citations=cits.get(resp["response_id"], []), adapter=adapter, settings=settings)
        except Exception as e:  # noqa: BLE001 - isolation boundary: one bad record never aborts the run
            r = {"run_id": run_id, "response_id": resp["response_id"], "status": "failed",
                 "reason": f"internal_error:{type(e).__name__}", "labels": None, "components": None, "score": None,
                 "competitors": [], "citations": {}, "evidence": [], "flags": [], "rule_labels": None,
                 "prompt_category": None,
                 "trace": {"execution_mode": adapter.mode, "provider": adapter.provider, "model": adapter.model,
                           "prompt_version": CLASSIFIER_PROMPT_VERSION, "error": str(e)[:300],
                           "traceback_tail": traceback.format_exc().splitlines()[-3:]}}
        _insert_result(conn, r)  # written (and committed) per response: a later failure never erases it
        _commit(conn)
        results.append(r)

    counts = {"eligible": len(responses),
              "succeeded": sum(r["status"] == "succeeded" for r in results),
              "failed": sum(r["status"] == "failed" for r in results),
              "skipped": sum(r["status"] == "skipped" for r in results)}
    usage = {"calls": sum(bool(r["trace"].get("llm_called")) for r in results),
             "input_tokens": sum(r["trace"].get("input_tokens") or 0 for r in results),
             "output_tokens": sum(r["trace"].get("output_tokens") or 0 for r in results),
             "latency_ms_total": sum(r["trace"].get("latency_ms") or 0 for r in results),
             "llm_skipped_no_mention": sum(r["trace"].get("llm_skipped") == "no_mention" for r in results),
             "budget_used": adapter.budget.used, "budget_max": adapter.budget.max_calls,
             "cost_usd": None, "cost_note": "not computed: no price table configured; tokens recorded instead",
             "wall_ms": 0}
    error = None
    content = None
    try:
        content, syn_info = _build_content(run_id, ds, responses, prompts, cits, results, counts, adapter)
        if syn_info.get("method") == "llm":
            usage["calls"] += 1
            usage["input_tokens"] += syn_info.get("input_tokens") or 0
            usage["output_tokens"] += syn_info.get("output_tokens") or 0
            usage["latency_ms_total"] += syn_info.get("latency_ms") or 0
        elif syn_info.get("error_code") or syn_info.get("method") == "template_fallback":
            usage["synthesis_fallback"] = syn_info.get("fallback_reason")
    except Exception as e:  # noqa: BLE001
        error = f"report_build_failed:{type(e).__name__}: {str(e)[:300]}"
    usage["wall_ms"] = int((time.monotonic() - t0) * 1000)

    if counts["succeeded"] == 0:
        status = "failed"
        error = error or "no response was analysed successfully"
    elif error:
        status = "failed"
    elif counts["failed"]:
        status = "completed_with_errors"
    else:
        status = "completed"
    conn.execute(
        "UPDATE analysis_runs SET status=?, counts_json=?, llm_usage_json=?, report_content_json=?, error=?, finished_at=? "
        "WHERE id=?",
        (status, dumps(counts), dumps(usage), dumps(content) if content is not None else None, error, now_iso(), run_id))
    _commit(conn)


def execute_run_guarded(conn, *, run_id: str, dataset_id: str, settings, adapter) -> str | None:
    """execute_run, but a crash (e.g. 'database is locked' on a write) marks the run failed instead of leaving it
    'running'. Returns the error text, or None on success. Used by both the synchronous and the background path."""
    try:
        execute_run(conn, run_id=run_id, dataset_id=dataset_id, settings=settings, adapter=adapter)
        return None
    except Exception as e:  # noqa: BLE001 - the run row must never stay 'running' after its worker died
        log.exception("analysis run %s crashed", run_id)
        err = f"run_crashed:{type(e).__name__}: {str(e)[:300]}"
        if conn.in_transaction:
            conn.rollback()
        conn.execute("UPDATE analysis_runs SET status='failed', error=?, finished_at=? WHERE id=? AND status='running'",
                     (err, now_iso(), run_id))
        return err


def execute_run_in_background(db_path: str, *, run_id: str, dataset_id: str, settings, adapter) -> None:
    """Thread target for background runs: own connection, guarded like the synchronous path."""
    conn = connect(db_path)
    try:
        execute_run_guarded(conn, run_id=run_id, dataset_id=dataset_id, settings=settings, adapter=adapter)
    finally:
        conn.close()


def fail_interrupted_runs(conn) -> int:
    """At startup: runs still 'running' belong to a worker that no longer exists (process restarted)."""
    cur = conn.execute("UPDATE analysis_runs SET status='failed', error=?, finished_at=? WHERE status='running'",
                       ("interrupted: the service restarted while this run was in progress", now_iso()))
    return cur.rowcount


def _build_content(run_id, ds, responses, prompts, cits, results, counts, adapter):
    resp_by_id = {r["response_id"]: r for r in responses}
    agg = aggregate.compute_aggregates(results, resp_by_id, prompts, cits)
    rows = aggregate.enrich(results, resp_by_id, prompts)
    synthetic = _is_synthetic(ds, responses)
    cands = diagnostics.generate_candidates(agg, rows, resp_by_id, prompts)
    chosen = diagnostics.select_top(cands, 3)
    diags, rems, syn_info = diagnostics.synthesize(chosen, synthetic=synthetic, adapter=adapter, run_key=run_id)
    warnings = []
    if synthetic:
        warnings.append(SYNTHETIC_WARNING)
    recorded = sorted({(str(r["trace"].get("recorded_mode")), str(r["trace"].get("recorded_model")))
                       for r in results if r["trace"].get("recorded_mode")})
    if adapter.mode == "stub" or (adapter.mode == "replay" and (not recorded or any(m == "stub" for m, _ in recorded))):
        warnings.append(f"Model-quality results unverified: execution mode {adapter.mode}"
                        + (" (replay of stub recordings: not a model result)." if adapter.mode == "replay" else "."))
    if adapter.mode == "replay" and recorded:
        warnings.append("Replay of recorded model outputs (" + ", ".join(f"{m}: {mdl}" for m, mdl in recorded)
                        + "); no model was called in this run. One recorded run per model: no run-to-run variance.")
    if counts["failed"]:
        warnings.append(f"{counts['failed']} of {counts['eligible']} responses failed analysis and are excluded from rates and scores (listed in coverage.failures).")
    if syn_info.get("method") == "template_fallback":
        warnings.append("Diagnostic narrative fell back to templates: " + str(syn_info.get("fallback_reason")))
    o = agg["overall"]
    summary = (f"{'[SYNTHETIC] ' if synthetic else ''}{counts['eligible']} responses eligible: {counts['succeeded']} succeeded, "
               f"{counts['failed']} failed, {counts['skipped']} skipped. Kasparro mention rate {o['rates']['mention']['num']}/"
               f"{o['rates']['mention']['den']}, recommendation rate {o['rates']['recommendation']['num']}/"
               f"{o['rates']['recommendation']['den']}, negative {o['rates']['negative']['num']}/{o['rates']['negative']['den']}; "
               f"mean vis-v1 score {o['mean_score']} over succeeded responses (execution mode: {adapter.mode}).")
    scores = dict(agg)
    scores["diagnostic_candidates"] = [{k: c[k] for k in ("type", "kind", "impact", "affected", "severity")} for c in cands]
    scores["synthesis"] = syn_info
    content = {
        "schema_version": REPORT_SCHEMA_VERSION,
        "analysis_run_id": run_id,
        "dataset": {"id": ds["id"], "name": ds.get("name"), "source_kind": ds.get("source_kind"), "synthetic": synthetic},
        "execution": {"mode": adapter.mode, "provider": adapter.provider,
                      "model": adapter.model or (", ".join(sorted({str(r["trace"].get("recorded_model")) for r in results
                                                                   if r["trace"].get("recorded_model")})) or None),
                      "classifier_prompt_version": CLASSIFIER_PROMPT_VERSION,
                      "synthesis_prompt_version": SYNTHESIS_PROMPT_VERSION, "scoring_version": SCORING_VERSION,
                      "category_version": CATEGORY_VERSION, "synthesis_method": syn_info.get("method"),
                      "replay_namespace": getattr(adapter, "namespace", None) if adapter.mode == "replay" else None,
                      # replay: which recorded model(s) produced the outputs being replayed (from the replay files)
                      "recorded_from": sorted({f"{r['trace'].get('recorded_mode')}:{r['trace'].get('recorded_model')}"
                                               for r in results if r["trace"].get("recorded_mode")}) or None},
        "coverage": {**counts,
                     "failures": [{"response_id": r["response_id"], "reason": r["reason"]} for r in results if r["status"] == "failed"],
                     "skipped_list": [{"response_id": r["response_id"], "reason": r["reason"]} for r in results if r["status"] == "skipped"]},
        "scores": scores,
        "summary": summary[:5000],
        "diagnostics": diags,
        "remedies": rems,
        "analyst_notes": "",
        "warnings": warnings,
    }
    content = ReportContent.model_validate(content).model_dump(mode="json")
    return content, syn_info


def get_run(conn, run_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM analysis_runs WHERE id = ?", (run_id,)).fetchone()
    if row is None:
        return None
    r = dict(row)
    failures = [dict(x) for x in conn.execute(
        "SELECT response_id, status, reason FROM response_results WHERE run_id = ? AND status != 'succeeded' ORDER BY response_id",
        (run_id,))]
    return {
        "id": r["id"], "run_id": r["id"], "dataset_id": r["dataset_id"], "status": r["status"],
        "execution_mode": r["execution_mode"], "provider": r["llm_provider"], "model": r["llm_model"],
        "versions": {"classifier_prompt": r["classifier_prompt_version"], "synthesis_prompt": r["synthesis_prompt_version"],
                     "scoring": r["scoring_version"], "category": r["category_version"]},
        "counts": _loads(r["counts_json"]), "usage": _loads(r["llm_usage_json"]), "config": _loads(r["config_json"]),
        "error": r["error"], "created_by": r["created_by"], "started_at": r["started_at"], "finished_at": r["finished_at"],
        "not_succeeded": failures,
        "has_report_content": r["report_content_json"] is not None,
        # replay runs call no model: say which recorded model's outputs were replayed
        "replay": _replay_provenance(r),
    }


def _replay_provenance(r) -> dict | None:
    if r["execution_mode"] != "replay" or r["report_content_json"] is None:
        return None
    ex = (_loads(r["report_content_json"]) or {}).get("execution") or {}
    return {"namespace": ex.get("replay_namespace"), "recorded_from": ex.get("recorded_from")}


def get_results(conn, run_id: str) -> list[dict]:
    """Per-response results with JSON columns decoded (for API/inspection)."""
    out = []
    for x in conn.execute("SELECT * FROM response_results WHERE run_id = ? ORDER BY response_id", (run_id,)):
        d = dict(x)
        for k in ("labels", "competitors", "citations", "components", "evidence", "flags", "rule_labels", "trace"):
            d[k] = _loads(d.pop(f"{k}_json"))
        out.append(d)
    return out


def build_report_content(conn, run_id: str) -> dict:
    row = conn.execute("SELECT report_content_json, status FROM analysis_runs WHERE id = ?", (run_id,)).fetchone()
    if row is None:
        raise LookupError(f"analysis run {run_id!r} not found")
    if row[0] is None:
        raise ValueError(f"analysis run {run_id!r} has no report content (status {row[1]})")
    return json.loads(row[0])
