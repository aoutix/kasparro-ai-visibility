"""One-command evaluation runner.

    .venv/bin/python -m eval.run_eval [--pack real|synthetic] [--mode replay|stub|live|local]
                                      [--replay-namespace NAME] [--compare rules,stub,replay:real_qwen14b,...]
                                      [--split all|tuning|final|blind]   (the report always shows every split)

Default: --pack real (the supplied Kasparro pack in pack/, 31 Jul 2026 snapshot), --mode replay with namespace
$REPLAY_NAMESPACE (else "real_qwen14b" for the real pack, "synthetic" for the synthetic fixture).
--pack synthetic is kept as a controlled fixture (data_synthetic/, with a GROUND_TRUTH sanity section).

Comparison of the rule baseline with one or more approach runs on the SAME hand-labelled cases:
    .venv/bin/python -m eval.run_eval --pack real --compare rules,replay:real_qwen14b,replay:real_qwen7b,replay:real_llama8b
("rules" is the rule baseline, which is always included; each other entry runs the application pipeline once.)

Real-model run (model quality is only VERIFIED by a real model, not by stub):
    LLM_MODE=local LOCAL_BASE_URL=http://localhost:11434/v1 LOCAL_MODEL=qwen2.5:14b-instruct LLM_TIMEOUT_S=300 \
        .venv/bin/python -m eval.run_eval --pack real --mode local

Builds a fresh temp SQLite DB, imports the chosen pack via app.ingest.import_dataset, runs the application's
analysis pipeline (app.analysis.pipeline.run_analysis) and the rule baseline over the same cases, grades
deterministically (eval/grader.py) and writes eval/results/results_<pack>_<label>.json + report_<pack>_<label>.md.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval import grader as G  # noqa: E402

CASES = ROOT / "eval" / "cases"
RESULTS = ROOT / "eval" / "results"
PACK = ROOT / "data_synthetic"          # kept for backwards compatibility
PACKS = {
    "synthetic": {"dir": ROOT / "data_synthetic", "source_kind": "synthetic", "labels": ["labels_v1.jsonl"],
                  "label_version": "labels-v1", "diag": "diagnostic_checks_v1.json", "default_ns": "synthetic",
                  "case_source": "synthetic_pack", "name": "SYNTHETIC stand-in pack (data_synthetic/)"},
    "real": {"dir": ROOT / "pack", "source_kind": "real_pack",
             "labels": ["real_labels_v1.jsonl", "real_labels_blind_v1.jsonl"], "kaspr_audit": "kaspr_audit_v1.jsonl",
             "label_version": "real-labels-v1 + real-labels-blind-v1", "diag": "diagnostic_checks_real_v1.json",
             "default_ns": "real_qwen14b",
             "case_source": "real_pack", "name": "REAL Kasparro pack (pack/data, 31 Jul 2026 snapshot)"},
}
BANNER = "MODEL QUALITY UNVERIFIED (replay/stub, synthetic data)"
REAL_BANNER = ("REAL Kasparro pack (31 Jul 2026 snapshot). Labels by AI assistants for the candidate: 10 purposive "
               "(tuning 4 / final 6) + 20 blind random (labeller never saw system output) + 2 own edge cases. "
               "Small n: indicative only.")
LIVE_CMD = "LLM_MODE=live ANTHROPIC_API_KEY=... .venv/bin/python -m eval.run_eval --mode live"
LOCAL_CMD = ("LOCAL_BASE_URL=http://localhost:11434/v1 LOCAL_MODEL=qwen2.5:14b-instruct LLM_TIMEOUT_S=300 "
             ".venv/bin/python -m eval.run_eval --pack real --mode local")


# ------------------------------------------------------------------ helpers
def _pred_from_result(res: dict) -> dict:
    return {"status": res["status"], "reason": res.get("reason"), "labels": res.get("labels"),
            "position": res.get("position"), "competitors": res.get("competitors") or [],
            "citations": res.get("citations") or None, "components": res.get("components"), "score": res.get("score"),
            "flags": res.get("flags") or [], "category": res.get("prompt_category")}


def _pred_from_rules(rc: dict, csum: dict, scoring, category: str | None = None) -> dict:
    comp = scoring.compute_components(rc["labels"], rc["position"], csum["own_domain"])
    return {"status": "succeeded", "reason": None, "labels": rc["labels"], "position": rc["position"],
            "competitors": rc["competitors"], "citations": csum, "components": comp,
            "score": scoring.compute_score(comp), "flags": [], "category": category}


def _jl(path):
    return G.load_jsonl(path) if Path(path).exists() else []


def _fmt(x, pct=False):
    if x is None:
        return "n/a"
    return f"{x*100:.0f}%" if pct else f"{x:.2f}"


def parse_system(spec: str, default_ns: str) -> dict:
    """'rules' | 'stub' | 'live' | 'local' | 'replay' | 'replay:NS' -> {"name","mode","namespace"}."""
    spec = spec.strip()
    if spec in ("rules", "baseline"):
        return {"name": "rules", "mode": "rules", "namespace": None}
    if spec.startswith("replay"):
        ns = spec.split(":", 1)[1].strip() if ":" in spec else default_ns
        if not ns:
            raise ValueError("empty replay namespace")
        return {"name": f"replay:{ns}", "mode": "replay", "namespace": ns}
    if spec in ("stub", "live", "local"):
        return {"name": spec, "mode": spec, "namespace": None}
    raise ValueError(f"unknown system {spec!r} (use rules, stub, live, local, replay or replay:NAMESPACE)")


def _cell(m):
    return f"P={_fmt(m['precision'])} R={_fmt(m['recall'])} F1={_fmt(m['f1'])} agree={m['tp']+m['tn']}/{m['n']}"


def _table_multi(names: list[str], evs: list[dict]) -> list[str]:
    lines = ["| metric | " + " | ".join(names) + " |", "|---|" + "---|" * len(names)]
    def row(label, f):
        lines.append(f"| {label} | " + " | ".join(f(e) for e in evs) + " |")
    for lab in G.LABELS:
        row(lab, lambda e, lab=lab: _cell(e["labels"][lab]))
    row("entity confusion (Kaspr) flag", lambda e: _cell(e["entity_confusion"]) if e["entity_confusion"]["n"] else "n/a")
    row("position exact (expected non-null)", lambda e: f"{e['position']['correct']}/{e['position']['n']}")
    row("position given where gold has none", lambda e: str(e["position"]["spurious"]))
    row("competitors (micro)", lambda e: f"P={_fmt(e['competitors']['precision'])} R={_fmt(e['competitors']['recall'])}")
    row("citation occurrences / unique / own-domain exact",
        lambda e: f"{e['citations']['occurrences_exact']}/{e['citations']['unique_exact']}/{e['citations']['own_domain_exact']} of {e['citations']['n']}")
    row("system components match expected", lambda e: f"{e['scores']['components_ok']}/{e['scores']['n']}")
    row("system score matches expected (exact)", lambda e: f"{e['scores']['score_ok']}/{e['scores']['n']}")
    row("mean abs score error", lambda e: _fmt(e["scores"]["mean_abs_error"]))
    row("status eligible/succ/failed/skipped",
        lambda e: f"{e['status']['eligible']}/{e['status']['succeeded']}/{e['status']['failed']}/{e['status']['skipped']}")
    return lines


def _table_for(name_a: str, ev_a: dict, name_b: str, ev_b: dict) -> list[str]:   # backwards-compatible 2-column form
    return _table_multi([name_a, name_b], [ev_a, ev_b])


def model_quality_note(system: dict) -> str:
    """Mode-specific wording about what the numbers can and cannot say about model quality."""
    mode = system["mode"]
    if mode == "rules":
        return "deterministic rule baseline (`rules.rule_classify`); no model involved"
    if mode == "stub":
        return "stub adapter = a rule heuristic, NOT a model: MODEL QUALITY UNVERIFIED (exercises the pipeline mechanics only)"
    if mode in ("live", "local"):
        return (f"real-model run executed now (provider `{system.get('provider')}`, model `{system.get('model')}`); "
                "single run, no variance estimate")
    prov = system.get("replay_provenance") or []
    if not prov:
        return (f"replay namespace `{system.get('namespace')}` had no usable recordings: every call is a visible "
                "`replay_miss` failure; MODEL QUALITY UNVERIFIED")
    parts = []
    for p in prov:
        rm = p.get("recorded_mode")
        if rm == "local":
            parts.append(f"replay of ONE recorded LOCAL-model run (provider `{p.get('recorded_provider')}`, model "
                         f"`{p.get('recorded_model')}`): real model outputs, but a single run with no variance estimate")
        elif rm == "live":
            parts.append(f"replay of ONE recorded hosted-model run (provider `{p.get('recorded_provider')}`, model "
                         f"`{p.get('recorded_model')}`); single run")
        elif rm == "session_relay":
            parts.append(f"replay recorded via SESSION RELAY (a Claude model answering the adapter prompts through an agent "
                         f"harness, model `{p.get('recorded_model')}`); not an approved provider run; single run")
        elif rm == "stub":
            parts.append("replay of STUB recordings: not a model result; MODEL QUALITY UNVERIFIED")
        else:
            parts.append(f"replay recorded in mode `{rm}` (provider `{p.get('recorded_provider')}`, model `{p.get('recorded_model')}`)")
    return "; ".join(parts)


# ------------------------------------------------------------------ one approach run
def run_system(system: dict, *, conn, dataset_id, base_env, pack_cfg, pack_cases, inline_cases, ctx, allow_fallback):
    """Run the application pipeline once with the given adapter; return predictions for every case + run metadata."""
    from app.config import load_settings
    from app.analysis.classify import classify_response
    from app.analysis.llm import make_adapter
    from app.analysis.pipeline import run_analysis

    mode = system["mode"]
    notices = []
    env = dict(base_env)
    env["LLM_MODE"] = mode
    settings = load_settings(env)
    if mode == "live" and not settings.anthropic_api_key:
        raise SystemExit("ERROR: --mode live needs ANTHROPIC_API_KEY (and optional ANTHROPIC_MODEL). Example:\n  " + LIVE_CMD)
    if mode == "local":
        print(f"NOTE: local mode uses {settings.local_base_url} model {settings.local_model}", file=sys.stderr)
    if mode == "replay":
        rdir = Path(settings.replay_dir) / system["namespace"]
        if not rdir.exists() or not any(rdir.iterdir()):
            if allow_fallback:
                notices.append(f"replay files missing in {rdir}; FELL BACK TO STUB mode")
                print("NOTICE: " + notices[-1])
                system = {"name": "stub", "mode": "stub", "namespace": None, "fallback_from": system["name"]}
                mode = "stub"
                env["LLM_MODE"] = mode
                settings = load_settings(env)
            else:
                notices.append(f"replay namespace dir {rdir} missing or empty: every response will fail with replay_miss")
                print("NOTICE: " + notices[-1])
    adapter = make_adapter(settings, mode, namespace=system.get("namespace"))
    run_id = run_analysis(conn, dataset_id=dataset_id, settings=settings, created_by="eval", mode=mode, adapter=adapter)
    run_row = dict(conn.execute("SELECT * FROM analysis_runs WHERE id=?", (run_id,)).fetchone())

    rr, traces = {}, []
    for row in conn.execute("SELECT * FROM response_results WHERE run_id=?", (run_id,)):
        d = dict(row)
        rr[d["response_id"]] = {
            "response_id": d["response_id"], "status": d["status"], "reason": d["reason"],
            "prompt_category": d["prompt_category"],
            "labels": json.loads(d["labels_json"]) if d["labels_json"] else None, "position": d["position"],
            "competitors": json.loads(d["competitors_json"] or "[]"), "citations": json.loads(d["citations_json"] or "null"),
            "components": json.loads(d["components_json"]) if d["components_json"] else None, "score": d["score"],
            "flags": json.loads(d["flags_json"] or "[]")}
        try:
            traces.append(json.loads(d.get("trace_json") or "{}"))
        except json.JSONDecodeError:
            pass
    provenance = sorted({(t.get("recorded_mode"), t.get("recorded_provider"), t.get("recorded_model"))
                         for t in traces if t.get("recorded_mode")}, key=str)

    preds, cats = {}, {}
    for c in pack_cases:
        rid = c["response_id"]
        preds[c["case_id"]] = _pred_from_result(rr[rid]) if rid in rr else {"status": "failed", "reason": "no_result_row", "labels": None}
        cats[c["case_id"]] = rr[rid]["prompt_category"] if rid in rr else None

    # inline cases (own edge cases / inline regression) go through the same classify_response. In replay mode
    # they are tried against the replay namespace first; a replay_miss falls back to the stub adapter (disclosed).
    edge_adapter = make_adapter(settings, mode, namespace=system.get("namespace"))
    edge_modes = set()
    for c in inline_cases:
        resp = {"response_id": c["case_id"], "prompt_id": "edge", "engine": c.get("engine", "chatgpt"),
                "answer_text": c["answer_text"], "answer_markdown": c["answer_markdown"]}
        cits = [dict(x, response_id=c["case_id"], normalized_url=x["url"]) for x in c["citations"]]
        prm = {"prompt_id": "edge", "text": c.get("prompt_text") or "edge case prompt"}
        res = classify_response(run_id="edge", response=resp, prompt=prm, citations=cits, adapter=edge_adapter, settings=settings)
        used = edge_adapter.mode
        if mode == "replay" and res["status"] == "failed" and "replay_miss" in str(res.get("reason")):
            res = classify_response(run_id="edge", response=resp, prompt=prm, citations=cits,
                                    adapter=make_adapter(settings, "stub"), settings=settings)
            used = "stub (replay_miss fallback)"
        edge_modes.add(used)
        preds[c["case_id"]] = _pred_from_result(res)
        cats[c["case_id"]] = res.get("prompt_category")

    results_list = [{"response_id": rid, "status": v["status"], "reason": v["reason"]} for rid, v in rr.items()]
    meta = {"name": system["name"], "mode": mode, "namespace": system.get("namespace"),
            "fallback_from": system.get("fallback_from"), "run_id": run_id, "run_status": run_row.get("status"),
            "provider": run_row.get("llm_provider"), "model": run_row.get("llm_model"),
            "replay_provenance": [{"recorded_mode": a, "recorded_provider": b, "recorded_model": c} for a, b, c in provenance],
            "edge_case_adapter": ", ".join(sorted(edge_modes)) or None, "notices": notices,
            "coverage": {**G.status_counts(results_list), "pipeline_counts": json.loads(run_row.get("counts_json") or "{}")}}
    meta["model_quality"] = model_quality_note(meta)
    diags = None
    if run_row.get("report_content_json"):
        diags = [{"id": d.get("id"), "kind": d.get("kind"), "title": d.get("title")}
                 for d in json.loads(run_row["report_content_json"]).get("diagnostics") or []]
    return {"meta": meta, "preds": preds, "categories": cats, "rr": rr, "diagnostics": diags}


# ------------------------------------------------------------------ main
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m eval.run_eval")
    ap.add_argument("--pack", default="real", choices=["real", "synthetic"])
    ap.add_argument("--mode", default="replay", choices=["replay", "stub", "live", "local"])
    ap.add_argument("--replay-namespace", default=None,
                    help="replay namespace under REPLAY_DIR (default: $REPLAY_NAMESPACE, else real_qwen14b / synthetic)")
    ap.add_argument("--compare", default=None,
                    help="comma list of systems, e.g. rules,replay:real_qwen14b,replay:real_llama8b (rules baseline always included)")
    ap.add_argument("--split", default="all", choices=["all", "tuning", "final", "blind"])
    args = ap.parse_args(argv)

    from app.config import load_settings
    from app.contracts import (CATEGORY_VERSION, CLASSIFIER_PROMPT_VERSION, SCORING_VERSION, SYNTHESIS_PROMPT_VERSION)
    from app.db import connect, init_db
    from app.ingest import import_dataset
    from app.analysis import rules, scoring
    from app.analysis.evidence import find_quote

    pk = PACKS[args.pack]
    default_ns = args.replay_namespace or os.environ.get("REPLAY_NAMESPACE") or pk["default_ns"]
    try:
        if args.compare:
            systems = [parse_system(s, default_ns) for s in args.compare.split(",") if s.strip()]
        else:
            systems = [parse_system("replay:" + default_ns if args.mode == "replay" else args.mode, default_ns)]
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    approach_systems = [s for s in systems if s["mode"] != "rules"]
    seen = set()
    approach_systems = [s for s in approach_systems if not (s["name"] in seen or seen.add(s["name"]))]

    tmpdir = tempfile.mkdtemp(prefix="kasparro_eval_")
    env = dict(os.environ)
    env["DATABASE_PATH"] = str(Path(tmpdir) / "eval.db")
    settings = load_settings({**env, "LLM_MODE": "stub"})

    # ---- cases
    labels_cases = [c for f in pk["labels"] for c in _jl(CASES / f)]
    if not labels_cases:
        print(f"ERROR: no labels in {[str(CASES / f) for f in pk['labels']]}", file=sys.stderr)
        return 2
    dup = sorted({c["response_id"] for c in labels_cases if sum(x["response_id"] == c["response_id"] for x in labels_cases) > 1})
    if dup:
        print(f"ERROR: a response is labelled twice across label files: {dup}", file=sys.stderr)
        return 2
    edge_cases = _jl(CASES / "edge_cases_v1.jsonl")
    regression = _jl(CASES / "regression_v1.jsonl")
    pack_cases = G.filter_split(labels_cases, args.split)
    inline_cases = G.filter_split(edge_cases, args.split)
    reg_pack = [c for c in regression if c.get("source") == pk["case_source"]]
    reg_inline = [c for c in regression if c.get("source") not in ("synthetic_pack", "real_pack")]
    regression = reg_pack + reg_inline
    all_cases = pack_cases + inline_cases

    # ---- DB + import (the application's real path)
    conn = connect(settings.database_path)
    init_db(conn)
    imp = import_dataset(conn, name=f"eval-{args.pack}", source_kind=pk["source_kind"], created_by="eval", pack_dir=pk["dir"])
    dataset_id = imp["dataset_id"]
    resp_rows = {r["response_id"]: dict(r) for r in conn.execute("SELECT * FROM responses")}
    cites = {}
    for r in conn.execute("SELECT * FROM citations"):
        cites.setdefault(r["response_id"], []).append(dict(r))
    missing = [c["case_id"] for c in pack_cases + reg_pack if c["response_id"] not in resp_rows]
    if missing:
        print(f"ERROR: labelled responses not in the imported pack: {missing}", file=sys.stderr)
        return 2

    # ---- rule baseline on the same cases
    baseline, base_cat = {}, {}
    for c in pack_cases + reg_pack:
        rid = c["response_id"]
        r = resp_rows[rid]
        rc = rules.rule_classify(r["answer_text"], r["answer_markdown"], cites.get(rid, []))
        baseline[c["case_id"]] = _pred_from_rules(rc, rules.citation_summary(cites.get(rid, [])), scoring)
    for c in inline_cases + reg_inline:
        cits = [dict(x, response_id=c["case_id"], normalized_url=x["url"]) for x in c["citations"]]
        rc = rules.rule_classify(c["answer_text"], c["answer_markdown"], cits)
        baseline[c["case_id"]] = _pred_from_rules(rc, rules.citation_summary(cits), scoring)

    # ---- approach runs (one pipeline run per system)
    runs = []
    for s in approach_systems:
        runs.append(run_system(s, conn=conn, dataset_id=dataset_id, base_env=env, pack_cfg=pk,
                               pack_cases=pack_cases + reg_pack, inline_cases=inline_cases + reg_inline, ctx=None,
                               allow_fallback=not args.compare))
    names = ["rules (baseline)"] + [f"{r['meta']['name']} (pipeline)" for r in runs]
    predsets = [baseline] + [r["preds"] for r in runs]

    # ---- grading
    def grade(cs):
        return [G.evaluate(cs, p) for p in predsets]

    splits = {}
    for sp in ("tuning", "final", "blind"):
        cs = [c for c in all_cases if c["split"] == sp]
        if cs:
            splits[sp] = grade(cs)
    held = [c for c in all_cases if c["split"] in ("final", "blind")]
    if held and "blind" in splits:
        splits["held_out"] = grade(held)
    splits["all"] = grade(all_cases)
    categories = {r["meta"]["name"]: G.category_match(all_cases, r["preds"], r["categories"]) for r in runs}
    score_verify = G.verify_expected_scores(all_cases, scoring.compute_components, scoring.compute_score)

    reg_rows = []
    for c in regression:
        for who, pr in zip(names, predsets):
            p = pr.get(c["case_id"])
            ok = bool(p and p.get("labels") and all(p["labels"][k] == c["expected"][k] for k in G.LABELS)
                      and p.get("position") == c["expected"]["position"])
            reg_rows.append({"case_id": c["case_id"], "system": who, "pass": ok, "note": c.get("selection_reason", "")[:160]})

    # ---- diagnostic checks (pack-specific file; gold labels = this pack's hand labels)
    spec = json.loads((CASES / pk["diag"]).read_text())
    gold = {c["response_id"]: c["expected"] for c in labels_cases}
    responses = {rid: {"answer_text": r["answer_text"], "answer_markdown": r["answer_markdown"]} for rid, r in resp_rows.items()}
    diag = G.grade_diagnostic_checks(spec, responses, gold, find_quote)

    # ---- Kaspr audit (deterministic rule vs blind labels on every response containing "kaspr")
    kaspr_audit = None
    if pk.get("kaspr_audit") and (CASES / pk["kaspr_audit"]).exists():
        audit = _jl(CASES / pk["kaspr_audit"])
        kaspr_audit = G.grade_kaspr_audit(audit, resp_rows, cites, rules)

    # ---- cross-system agreement over the FULL pack (not only labelled cases)
    agreement = G.cross_system_agreement(
        {r["meta"]["name"]: r["rr"] for r in runs},
        rule_labels={rid: rules.rule_classify(r["answer_text"], r["answer_markdown"], cites.get(rid, []))["labels"]
                     for rid, r in resp_rows.items()},
        diagnostics={r["meta"]["name"]: r.get("diagnostics") for r in runs}) if runs else None

    # ---- generator-intent sanity (synthetic fixture only; NOT human labels)
    gt_eval = None
    if args.pack == "synthetic" and runs:
        gt = {d["response_id"]: d for d in _jl(pk["dir"] / "GROUND_TRUTH.jsonl") if "response_id" in d}
        gt_cases = []
        for rid, d in gt.items():
            e = {"mentioned": d["mentioned"], "absent": not d["mentioned"], "recommended": d["recommended"], "negative": d["negative"],
                 "position": d["position"], "competitors": d.get("competitors", []), "own_domain_cited": d["own_domain_cited"],
                 "citation_occurrences": len(cites.get(rid, [])), "citation_unique_urls": len({c["normalized_url"] for c in cites.get(rid, [])})}
            comp = scoring.compute_components({k: e[k] for k in G.LABELS}, e["position"], e["own_domain_cited"])
            gt_cases.append({"case_id": rid, "split": "gt", "expected": e, "expected_components": comp,
                             "expected_score": scoring.compute_score(comp)})
        gt_base = {}
        for rid in gt:
            r = resp_rows[rid]
            if not ((r["answer_text"] or "").strip() or (r["answer_markdown"] or "").strip()):
                gt_base[rid] = {"status": "skipped", "reason": "empty_answer", "labels": None}
                continue
            rc = rules.rule_classify(r["answer_text"], r["answer_markdown"], cites.get(rid, []))
            gt_base[rid] = _pred_from_rules(rc, rules.citation_summary(cites.get(rid, [])), scoring)
        gt_app = {rid: _pred_from_result(v) for rid, v in runs[0]["rr"].items()}
        gt_eval = {"names": ["rules (baseline)", names[1]],
                   "evals": [G.evaluate(gt_cases, gt_base), G.evaluate(gt_cases, gt_app)]}

    label = "compare" if args.compare else (runs[0]["meta"]["mode"] if runs[0]["meta"]["mode"] != "replay"
                                            else f"replay-{runs[0]['meta']['namespace']}")
    versions = {"classifier_prompt": CLASSIFIER_PROMPT_VERSION, "synthesis_prompt": SYNTHESIS_PROMPT_VERSION,
                "scoring": SCORING_VERSION, "category": CATEGORY_VERSION, "labels": pk["label_version"],
                "edge_cases": "labels-v1 (E01/E02, own constructed)", "diagnostic_checks": spec["version"]}
    banner = REAL_BANNER if args.pack == "real" else (
        BANNER if all(r["meta"]["mode"] in ("replay", "stub") for r in runs) else "real-model run (still synthetic data; n is tiny)")
    out = {"banner": banner, "pack": args.pack, "pack_name": pk["name"], "label": label,
           "systems": [{"name": "rules (baseline)", "mode": "rules", "model_quality": model_quality_note({"mode": "rules"})}]
                      + [r["meta"] for r in runs],
           "execution": {**runs[0]["meta"], "requested_mode": args.mode, "effective_mode": runs[0]["meta"]["mode"],
                         "edge_case_adapter": runs[0]["meta"]["edge_case_adapter"]},
           "versions": versions, "split_arg": args.split, "n_pack_cases": len(pack_cases), "n_edge_cases": len(inline_cases),
           "names": names, "splits": splits, "category": categories, "score_verification": score_verify,
           "diagnostic_checks": diag, "regression": reg_rows, "generator_intent_sanity": gt_eval,
           "kaspr_audit": kaspr_audit, "cross_system_agreement": agreement,
           "live_command": LIVE_CMD, "local_command": LOCAL_CMD,
           "per_case": {c["case_id"]: {n: p.get(c["case_id"]) for n, p in zip(names, predsets)} for c in all_cases + regression}}
    RESULTS.mkdir(parents=True, exist_ok=True)
    report = render(out, all_cases, names, predsets)
    files = [(f"results_{args.pack}_{label}.json", f"report_{args.pack}_{label}.md")]
    for jf, mf in files:
        (RESULTS / jf).write_text(json.dumps(out, indent=1, default=str, sort_keys=True))
        (RESULTS / mf).write_text(report)

    print(f"pack={args.pack} systems={[s['name'] for s in out['systems']]} split={args.split}")
    for r in runs:
        cv = r["meta"]["coverage"]
        print(f"  {r['meta']['name']}: run {r['meta']['run_id']} status={r['meta']['run_status']}; coverage {cv['eligible']} eligible / "
              f"{cv['succeeded']} ok / {cv['failed']} failed / {cv['skipped']} skipped")
    for sp in ("tuning", "final", "blind", "held_out"):
        if sp in splits:
            print(f"  {sp}: score-exact " + ", ".join(f"{n} {e['scores']['score_ok']}/{e['n_cases']}" for n, e in zip(names, splits[sp])))
    print(f"  diagnostic checks graded as expected: {diag['grader_ok']}/{diag['n']}; score verification {score_verify['score_ok']}/{score_verify['n']}")
    print(f"  wrote {RESULTS}/{files[0][1]}")
    return 0


# ------------------------------------------------------------------ report
def render(out: dict, cases: list[dict], names: list[str], predsets: list[dict]) -> str:
    real = out["pack"] == "real"
    L = [f"# Evaluation report: {out['pack_name']} ({out['label']})", "", f"> **{out['banner']}**"]
    if real:
        L.append("> Gold labels were written by an AI assistant (Claude Opus subagent) for the candidate before any model/stub "
                 "output was inspected; the candidate is to spot-check them. Purposive selection, tiny n: no prevalence claims.")
    else:
        L.append("> Labels were written by an AI assistant on SYNTHETIC responses; this is not a result about Kasparro and not a human-expert evaluation.")
    L.append("")
    L += ["## Systems and model-quality status", ""]
    for s in out["systems"]:
        L.append(f"- **{s['name']}**: {s['model_quality']}")
        if s.get("mode") != "rules":
            L.append(f"  - run `{s['run_id']}` status `{s['run_status']}`; provider `{s['provider']}`, model `{s['model'] or 'none called (replay)'}`"
                     + (f"; replay namespace `{s['namespace']}`" if s.get("namespace") else "")
                     + (f"; requested `{s['fallback_from']}` (fell back)" if s.get("fallback_from") else ""))
            for p in s.get("replay_provenance") or []:
                L.append(f"  - replay recorded from: mode `{p['recorded_mode']}`, provider `{p['recorded_provider']}`, model `{p['recorded_model']}`")
            L.append(f"  - own edge cases classified with: `{s['edge_case_adapter']}`")
            for n in s.get("notices") or []:
                L.append(f"  - NOTICE: {n}")
    L += ["", "- versions: " + ", ".join(f"{k}=`{v}`" for k, v in out["versions"].items()),
          f"- real-model command (local model): `{out['local_command']}`", ""]
    split_note = {
        "tuning": " Tuning cases may be inspected while fixing prompts and rules.",
        "final": " Purposive held-out cases. Caveat: RL09 (final) informed the kaspr-v2 rule, so the Kaspr flag on this split is not held-out.",
        "blind": " Seeded random sample labelled by a separate agent that never saw any system output; nothing was tuned on it.",
        "held_out": " final + blind together.",
        "all": ""}
    for sp in ("tuning", "final", "blind", "held_out", "all"):
        if sp not in out["splits"]:
            continue
        evs = out["splits"][sp]
        L += [f"## Split: {sp} (n={evs[0]['n_cases']})", "",
              "Baseline = rule classifier; other columns = the application pipeline with the named adapter. Same cases. "
              "Failed/skipped/missing predictions count as WRONG (never dropped)." + split_note[sp], ""]
        L += _table_multi(names, evs)
        L.append("")
    L += ["## Per-case outcomes (mentioned/recommended/negative, position, score)", "",
          "| case | split | expected | " + " | ".join(names) + " |", "|---|---|---|" + "---|" * len(names)]
    def fmt(p):
        if not p or p.get("labels") is None:
            return f"{(p or {}).get('status', 'none').upper()} ({(p or {}).get('reason')})"
        lab = p["labels"]
        kas = " kaspr-flag" if G.flag_present(p, "entity_confusion:kaspr") else ""
        return f"{int(lab['mentioned'])}{int(lab['recommended'])}{int(lab['negative'])} pos={p.get('position')} score={p.get('score')}{kas}"
    for c in cases:
        e = c["expected"]
        kas = " kaspr-confusion" if e.get("entity_confusion_kaspr") else ""
        L.append(f"| {c['case_id']} | {c['split']} | {int(e['mentioned'])}{int(e['recommended'])}{int(e['negative'])} pos={e['position']} "
                 f"score={c['expected_score']}{kas} | " + " | ".join(fmt(p.get(c["case_id"])) for p in predsets) + " |")
    L.append("")
    for name, cat in out["category"].items():
        L.append(f"Prompt category ({name}, system `{out['versions']['category']}` vs hand-read; plain string comparison): "
                 f"{cat['correct']}/{cat['n']} agree. Mismatches: " +
                 (", ".join(f"{r['case_id']} expected {r['expected']} got {r['got']}" for r in cat["rows"] if not r["ok"]) or "none"))
        L.append("")
    sv = out["score_verification"]
    L += ["## Deterministic score verification (vis-v1)", "",
          f"Recomputing `compute_components` + `compute_score` from the HAND labels reproduces the hand-computed expected values: "
          f"score {sv['score_ok']}/{sv['n']}, components {sv['components_ok']}/{sv['n']}.", "",
          "| case | expected | recomputed | ok |", "|---|---|---|---|"]
    for r in sv["rows"]:
        L.append(f"| {r['case_id']} | {r['expected_score']} | {r['recomputed_score']} | {r['score_ok'] and r['components_ok']} |")
    for s in out["systems"]:
        if s.get("mode") == "rules":
            continue
        cv = s["coverage"]
        L += ["", f"## Coverage: {s['name']} (full {'real' if real else 'synthetic'} pack run)", "",
              f"eligible={cv['eligible']} succeeded={cv['succeeded']} failed={cv['failed']} skipped={cv['skipped']} "
              f"(pipeline counts: `{cv['pipeline_counts']}`)", ""]
        for title, items in (("Failures (never dropped)", cv["failures"]), ("Skipped", cv["skips"])):
            if not items:
                L += [f"{title}: none", ""]
                continue
            by = defaultdict(list)
            for f in items:
                by[str(f["reason"])].append(str(f["id"]))
            L.append(f"{title}:")
            for reason, ids in sorted(by.items()):
                L.append(f"- `{reason}` x{len(ids)}: " + ", ".join(ids))
            L.append("")
    dg = out["diagnostic_checks"]
    L += ["", f"## Diagnostic / remedy checks (`{out['versions']['diagnostic_checks']}`; grader outcome == expected: {dg['grader_ok']}/{dg['n']})", "",
          "| check | expected | grader got | as expected |", "|---|---|---|---|"]
    for r in dg["rows"]:
        L.append(f"| {r['check_id']} | pass={r['expected_passed']} {r['expected_codes']} | pass={r['got_passed']} {r['got_codes']} | {r['grader_ok']} |")
    if out["regression"]:
        L += ["", "## Regression cases", "", "| case | system | pass | note |", "|---|---|---|---|"]
        for r in out["regression"]:
            L.append(f"| {r['case_id']} | {r['system']} | {r['pass']} | {r['note']} |")
    ka = out.get("kaspr_audit")
    if ka:
        L += ["", f"## Kaspr entity-confusion audit (rule `{ka['rule_version']}` vs blind labels, n={ka['n']})", "",
              "Every response whose text or citations contain \"kaspr\" (a broader net than the rule) was labelled blind by a "
              f"separate agent. Kind agreement {ka['kind_agree']}/{ka['n']}; confusion flag TP={ka['tp']} FP={ka['fp']} "
              f"FN={ka['fn']} TN={ka['tn']}. Responses with a rule signal outside the audit set: {ka['signals_outside_audit']}. "
              "Caveat: the rule was written after reading these answers' Kaspr sentences, so this is agreement with an "
              "independent labeller, not a held-out test.", "",
              "| response | engine | blind label kind | rule kind | agree |", "|---|---|---|---|---|"]
        for r in ka["rows"]:
            L.append(f"| {r['response_id'][:8]} | {r['engine']} | {r['label_kind']} | {r['rule_kind']} | {r['agree']} |")
    ag = out.get("cross_system_agreement")
    if ag:
        L += ["", "## Cross-system agreement on the full pack (all 150 responses, no gold labels)", "",
              "How much the conclusions depend on which classifier is used. Counts are over responses each system analysed "
              "successfully; pairwise agreement uses responses where Kasparro is mentioned and both systems succeeded.", "",
              "| system | succeeded | mentioned | recommended | negative | position given |", "|---|---|---|---|---|---|"]
        for name, c in ag["counts"].items():
            L.append(f"| {name} | {c['succeeded']} | {c['mentioned']} | {c['recommended']} | {c['negative']} | {c['position']} |")
        L += ["", "| pair | n | recommended agree | recommended kappa | negative agree | negative kappa |", "|---|---|---|---|---|---|"]
        for r in ag["pairs"]:
            L.append(f"| {r['a']} vs {r['b']} | {r['n']} | {r['recommended']['agree']} | {_fmt(r['recommended']['kappa'])} | "
                     f"{r['negative']['agree']} | {_fmt(r['negative']['kappa'])} |")
        if ag.get("diagnostics"):
            L += ["", "Top-3 diagnostics each system's run produces (same deterministic ranking):", ""]
            for name, ds in ag["diagnostics"].items():
                L.append(f"- **{name}**: " + "; ".join(f"{d['id']} ({d['kind']}) {d['title']}" for d in (ds or [])))
    g = out.get("generator_intent_sanity")
    if g:
        L += ["", "## Secondary sanity check vs GROUND_TRUTH (all 150) - GENERATOR INTENT, NOT HUMAN LABELS", "",
              "Failed/skipped responses count as wrong. Do not treat as accuracy.", ""]
        L += _table_multi(g["names"], g["evals"])
    L += ["", "## Grader limits", "",
          "See eval/README.md: small n (10 purposive + 20 blind + 2 edge cases), AI-written labels, exact string/set "
          "matching only, no LLM-as-judge; each model was recorded once, so run-to-run variance of one model is not "
          "measured (cross-model agreement is).", ""]
    return "\n".join(L)


if __name__ == "__main__":
    raise SystemExit(main())
