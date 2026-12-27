"""Deterministic evaluation grader (pure functions; no LLM-as-judge, no network, no randomness).

Prediction record (one per case_id; build it from a response_results row or from rule_classify):
    {"status": "succeeded"|"failed"|"skipped", "reason": str|None,
     "labels": {"mentioned","recommended","negative","absent"}|None, "position": int|None,
     "competitors": [str], "citations": {"total_occurrences": int, "unique_urls": int, "own_domain": bool}|None,
     "components": dict|None, "score": float|None}

Accounting rule: a case whose prediction is missing, failed or skipped is NEVER dropped. It is
counted as WRONG for every label (the opposite of the expected value), wrong for position (if a
position was expected), contributes zero competitors found, and is also listed separately.

All of this checks string/set equality against labels written by an AI assistant (see README
"Grader limits"). It cannot judge semantic quality of prose.
"""
from __future__ import annotations

import json
from pathlib import Path

LABELS = ("mentioned", "recommended", "negative", "absent")
SCORE_TOL = 1e-6


# ------------------------------------------------------------------ IO
def load_jsonl(path) -> list[dict]:
    out = []
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if line:
            out.append(json.loads(line))
    return out


def filter_split(cases: list[dict], split: str) -> list[dict]:
    return list(cases) if split == "all" else [c for c in cases if c["split"] == split]


# ------------------------------------------------------------------ math
def prf(tp: int, fp: int, fn: int, tn: int = 0) -> dict:
    """Precision/recall/F1/agreement. Undefined ratios are None (never silently 0 or 1).
    F1 is None only when precision or recall is undefined; when both are defined and 0, F1 is 0.0."""
    p = tp / (tp + fp) if (tp + fp) else None
    r = tp / (tp + fn) if (tp + fn) else None
    f1 = None if (p is None or r is None) else (2 * p * r / (p + r) if (p + r) > 0 else 0.0)
    n = tp + fp + fn + tn
    return {"tp": tp, "fp": fp, "fn": fn, "tn": tn, "n": n,
            "precision": p, "recall": r, "f1": f1, "agreement": ((tp + tn) / n) if n else None}


def _usable(pred) -> bool:
    return bool(pred) and pred.get("status") == "succeeded" and pred.get("labels") is not None


def label_confusion(cases: list[dict], preds: dict) -> dict:
    """Per-label confusion counts. Unusable predictions count as wrong (opposite of expected)."""
    out = {}
    for lab in LABELS:
        tp = fp = fn = tn = 0
        for c in cases:
            exp = bool(c["expected"][lab])
            p = preds.get(c["case_id"])
            got = bool(p["labels"][lab]) if _usable(p) else (not exp)
            if exp and got: tp += 1
            elif exp and not got: fn += 1
            elif not exp and got: fp += 1
            else: tn += 1
        out[lab] = prf(tp, fp, fn, tn)
    return out


def position_match(cases: list[dict], preds: dict) -> dict:
    rel = [c for c in cases if c["expected"].get("position") is not None]
    ok = 0
    detail = []
    for c in rel:
        p = preds.get(c["case_id"])
        got = p.get("position") if _usable(p) else None
        hit = _usable(p) and got == c["expected"]["position"]
        ok += int(hit)
        detail.append({"case_id": c["case_id"], "expected": c["expected"]["position"], "got": got, "ok": hit})
    # a position the system gives where the gold has none (an invented rank) is a separate error count
    spurious = [c["case_id"] for c in cases if c["expected"].get("position") is None
                and _usable(preds.get(c["case_id"])) and preds[c["case_id"]].get("position") is not None]
    return {"n": len(rel), "correct": ok, "accuracy": (ok / len(rel)) if rel else None, "detail": detail,
            "spurious": len(spurious), "spurious_ids": spurious}


def competitor_prf(cases: list[dict], preds: dict) -> dict:
    """Micro-averaged competitor-set precision/recall, case-insensitive exact name match."""
    tp = fp = fn = 0
    for c in cases:
        exp = {x.strip().lower() for x in c["expected"].get("competitors", [])}
        p = preds.get(c["case_id"])
        got = {x.strip().lower() for x in (p.get("competitors") or [])} if _usable(p) else set()
        tp += len(exp & got); fp += len(got - exp); fn += len(exp - got)
    r = prf(tp, fp, fn)
    r.pop("agreement"); r.pop("tn"); r.pop("n")
    return r


def citation_match(cases: list[dict], preds: dict) -> dict:
    occ = uniq = own = 0
    detail = []
    for c in cases:
        p = preds.get(c["case_id"])
        cit = (p.get("citations") or {}) if _usable(p) else {}
        e = c["expected"]
        o_ok = _usable(p) and cit.get("total_occurrences") == e["citation_occurrences"]
        u_ok = _usable(p) and cit.get("unique_urls") == e["citation_unique_urls"]
        w_ok = _usable(p) and bool(cit.get("own_domain")) == bool(e["own_domain_cited"])
        occ += o_ok; uniq += u_ok; own += w_ok
        if not (o_ok and u_ok and w_ok):
            detail.append({"case_id": c["case_id"], "expected": [e["citation_occurrences"], e["citation_unique_urls"], e["own_domain_cited"]],
                           "got": [cit.get("total_occurrences"), cit.get("unique_urls"), cit.get("own_domain")]})
    n = len(cases)
    return {"n": n, "occurrences_exact": occ, "unique_exact": uniq, "own_domain_exact": own, "mismatches": detail}


# ------------------------------------------------------------------ scores
def _components_equal(a: dict, b: dict) -> bool:
    for k in ("presence", "recommendation", "position", "own_citation", "negative"):
        if abs(float(a[k]) - float(b[k])) > SCORE_TOL:
            return False
    return bool(a.get("position_known")) == bool(b.get("position_known"))


def verify_expected_scores(cases: list[dict], compute_components, compute_score) -> dict:
    """Deterministic check of the vis-v1 implementation: recompute components + score from the
    HAND labels and compare with the hand-computed expected_components / expected_score."""
    rows = []
    for c in cases:
        e = c["expected"]
        comp = compute_components({k: e[k] for k in LABELS}, e.get("position"), bool(e["own_domain_cited"]))
        sc = compute_score(comp)
        rows.append({"case_id": c["case_id"], "expected_score": c["expected_score"], "recomputed_score": sc,
                     "score_ok": abs(sc - c["expected_score"]) <= SCORE_TOL,
                     "components_ok": _components_equal(comp, c["expected_components"])})
    return {"n": len(rows), "score_ok": sum(r["score_ok"] for r in rows),
            "components_ok": sum(r["components_ok"] for r in rows), "rows": rows}


def compare_system_scores(cases: list[dict], preds: dict) -> dict:
    """System's own components/score vs the hand expectation. Unusable predictions are wrong."""
    rows = []
    for c in cases:
        p = preds.get(c["case_id"])
        if _usable(p) and p.get("components") is not None and p.get("score") is not None:
            cok = _components_equal(p["components"], c["expected_components"])
            sok = abs(p["score"] - c["expected_score"]) <= SCORE_TOL
            got = p["score"]
        else:
            cok = sok = False; got = None
        rows.append({"case_id": c["case_id"], "expected_score": c["expected_score"], "system_score": got,
                     "components_ok": cok, "score_ok": sok})
    return {"n": len(rows), "score_ok": sum(r["score_ok"] for r in rows),
            "components_ok": sum(r["components_ok"] for r in rows),
            "mean_abs_error": (sum(abs(r["system_score"] - r["expected_score"]) if r["system_score"] is not None else r["expected_score"]
                                   for r in rows) / len(rows)) if rows else None,
            "rows": rows}


# ------------------------------------------------------------------ coverage
def status_counts(results: list[dict]) -> dict:
    """results: [{"response_id","status","reason"}]. Failures/skips are listed, never dropped."""
    succ = [r for r in results if r["status"] == "succeeded"]
    fail = [r for r in results if r["status"] == "failed"]
    skip = [r for r in results if r["status"] == "skipped"]
    other = [r for r in results if r["status"] not in ("succeeded", "failed", "skipped")]
    return {"eligible": len(results), "succeeded": len(succ), "failed": len(fail), "skipped": len(skip),
            "unknown_status": len(other),
            "failures": [{"id": r.get("response_id") or r.get("case_id"), "reason": r.get("reason")} for r in fail],
            "skips": [{"id": r.get("response_id") or r.get("case_id"), "reason": r.get("reason")} for r in skip]}


def case_status(cases: list[dict], preds: dict) -> dict:
    rows = []
    for c in cases:
        p = preds.get(c["case_id"])
        rows.append({"case_id": c["case_id"], "status": (p or {}).get("status", "failed"),
                     "reason": (p or {}).get("reason") if p else "no_prediction"})
    return status_counts(rows)


def evaluate(cases: list[dict], preds: dict) -> dict:
    return {"n_cases": len(cases), "status": case_status(cases, preds), "labels": label_confusion(cases, preds),
            "position": position_match(cases, preds), "competitors": competitor_prf(cases, preds),
            "citations": citation_match(cases, preds), "scores": compare_system_scores(cases, preds),
            "entity_confusion": flag_match(cases, preds, "entity_confusion_kaspr", "entity_confusion:kaspr")}


# ------------------------------------------------------------------ diagnostic checks
def _claim_tag(diag: dict, tags: dict) -> str | None:
    t = (tags or {}).get(diag.get("id"))
    if t:
        return t
    text = (diag.get("title", "") + " " + diag.get("pattern", "")).lower()
    if diag.get("kind") == "loss" and ("absent" in text or "not mentioned" in text):
        return "absent"
    if diag.get("kind") == "loss":
        return "loss"
    if diag.get("kind") == "win":
        return "win"
    return None


def check_diagnostics(content: dict, responses: dict, labels: dict, claim_tags: dict | None, find_quote) -> dict:
    """Report-level checks.

    responses: {response_id: {"answer_text","answer_markdown"}}
    labels:    {response_id: expected-dict (mentioned/recommended/negative/absent)} for responses we hold gold labels for
    Problem codes: quote_not_found (unsupported claim), unknown_response, claim_contradicted_by_labels
    (incorrect evidence), unverifiable_claim (response has no gold label; informational, not a failure),
    unknown_diagnostic / remedy_without_diagnostic (remedy linkage).
    """
    problems = []
    ids = set()
    for di, d in enumerate(content.get("diagnostics") or []):
        ids.add(d.get("id"))
        tag = _claim_tag(d, claim_tags)
        for ei, ev in enumerate(d.get("evidence") or []):
            path = f"diagnostics[{di}].evidence[{ei}]"
            rid = ev.get("response_id")
            r = responses.get(rid)
            if r is None:
                problems.append({"path": path, "code": "unknown_response", "message": f"response {rid!r} not in dataset"})
                continue
            if find_quote(ev.get("quote", ""), r.get("answer_text"), r.get("answer_markdown")) is None:
                problems.append({"path": path, "code": "quote_not_found", "message": f"quote not verbatim in {rid}"})
                continue
            lab = labels.get(rid)
            if lab is None:
                problems.append({"path": path, "code": "unverifiable_claim", "message": f"no gold label for {rid}", "informational": True})
                continue
            bad = None
            if tag == "absent" and not lab["absent"]:
                bad = "claims Kasparro absent but response is labelled mentioned"
            elif tag == "loss" and lab["recommended"]:
                bad = "loss claim cites a response where Kasparro is labelled recommended"
            elif tag == "negative" and not lab["negative"]:
                bad = "negative claim cites a response not labelled negative"
            elif tag in ("win", "recommended") and not lab["recommended"]:
                bad = "win claim cites a response not labelled recommended"
            if bad:
                problems.append({"path": path, "code": "claim_contradicted_by_labels", "message": f"{rid}: {bad}"})
    for ri, rem in enumerate(content.get("remedies") or []):
        addr = rem.get("addresses") or []
        if not addr:
            problems.append({"path": f"remedies[{ri}].addresses", "code": "remedy_without_diagnostic", "message": "addresses nothing"})
        for ai, did in enumerate(addr):
            if did not in ids:
                problems.append({"path": f"remedies[{ri}].addresses[{ai}]", "code": "unknown_diagnostic", "message": f"unknown diagnostic {did!r}"})
    hard = [p for p in problems if not p.get("informational")]
    return {"passed": not hard, "codes": sorted({p["code"] for p in hard}), "problems": problems}


def grade_diagnostic_checks(spec: dict, responses: dict, labels: dict, find_quote) -> dict:
    rows = []
    for ch in spec["checks"]:
        res = check_diagnostics(ch["content"], responses, labels, ch.get("claim_tags"), find_quote)
        exp = ch["expected"]
        ok = res["passed"] == exp["passed"] and res["codes"] == sorted(exp["problems"])
        rows.append({"check_id": ch["check_id"], "description": ch["description"], "expected_passed": exp["passed"],
                     "expected_codes": exp["problems"], "got_passed": res["passed"], "got_codes": res["codes"], "grader_ok": ok})
    return {"n": len(rows), "grader_ok": sum(r["grader_ok"] for r in rows), "rows": rows}


# ------------------------------------------------------------------ flags
def flag_present(pred, needle: str) -> bool:
    """True if the prediction carries the flag `needle` exactly (case-insensitive). Exact, so that related flags
    such as "kaspr_pages_cited" do not count as "entity_confusion:kaspr"."""
    return any(needle.lower() == str(f).lower() for f in ((pred or {}).get("flags") or []))


def flag_match(cases: list[dict], preds: dict, key: str, needle: str) -> dict:
    """Binary flag label (e.g. expected.entity_confusion_kaspr) vs 'any system flag contains needle'.
    Only cases whose expected dict carries `key` are graded; unusable predictions count as wrong."""
    tp = fp = fn = tn = 0
    rows = []
    for c in cases:
        if key not in c["expected"]:
            continue
        exp = bool(c["expected"][key])
        p = preds.get(c["case_id"])
        got = flag_present(p, needle) if _usable(p) else (not exp)
        if exp and got: tp += 1
        elif exp and not got: fn += 1
        elif not exp and got: fp += 1
        else: tn += 1
        rows.append({"case_id": c["case_id"], "expected": exp, "got": got})
    return {**prf(tp, fp, fn, tn), "rows": rows}


# ------------------------------------------------------------------ category
def category_match(cases: list[dict], preds: dict, prompt_categories: dict) -> dict:
    """Compare the system's rule-based prompt category with the hand-read category. `prompt_categories` {case_id: system_category}."""
    rows = []
    for c in cases:
        exp = c.get("prompt_category_expected")
        if exp is None:
            continue
        got = prompt_categories.get(c["case_id"])
        rows.append({"case_id": c["case_id"], "expected": exp, "got": got, "ok": got == exp})
    return {"n": len(rows), "correct": sum(r["ok"] for r in rows), "rows": rows}


# ------------------------------------------------------------------ Kaspr audit (deterministic rule vs blind labels)
AUDIT_KIND_MAP = {"about_kaspr_only": "answered_about_kaspr", "conflated": "kaspr_described_with_kasparro",
                  "hedged_with_kaspr_facts": "kaspr_described_with_kasparro",
                  "disambiguation_only": "kaspr_disambiguation_only", "citations_only": "kaspr_citations_only",
                  "none": None}


def grade_kaspr_audit(audit: list[dict], responses: dict, citations: dict, rules) -> dict:
    """Run rules.entity_confusion on each audited response and compare kind + confusion flag with the blind label.
    Also lists any response OUTSIDE the audit set where the rule fires (the audit set was drawn with a broader net)."""
    rows, tp, fp, fn, tn = [], 0, 0, 0, 0
    audited = {a["response_id"] for a in audit}
    for a in audit:
        r = responses[a["response_id"]]
        mentioned = bool(rules.detect_mentions(r["answer_text"], r["answer_markdown"]))
        ec = rules.entity_confusion(r["answer_text"], r["answer_markdown"], citations.get(a["response_id"], []), mentioned)
        want = AUDIT_KIND_MAP[a["kaspr_kind"]]
        exp, got = bool(a["entity_confusion_kaspr"]), bool(ec["detected"])
        tp += exp and got
        fp += got and not exp
        fn += exp and not got
        tn += not exp and not got
        rows.append({"response_id": a["response_id"], "engine": a.get("engine"), "label_kind": a["kaspr_kind"],
                     "rule_kind": ec["kind"], "agree": ec["kind"] == want, "expected": exp, "got": got})
    outside = []
    for rid, r in responses.items():
        if rid in audited:
            continue
        mentioned = bool(rules.detect_mentions(r["answer_text"], r["answer_markdown"]))
        if rules.entity_confusion(r["answer_text"], r["answer_markdown"], citations.get(rid, []), mentioned)["kind"]:
            outside.append(rid)
    return {"n": len(rows), "kind_agree": sum(r["agree"] for r in rows), "tp": tp, "fp": fp, "fn": fn, "tn": tn,
            **{k: v for k, v in prf(tp, fp, fn, tn).items() if k in ("precision", "recall", "f1")},
            "rule_version": getattr(rules, "KASPR_RULE_VERSION", None), "signals_outside_audit": len(outside),
            "outside_ids": outside, "rows": rows}


# ------------------------------------------------------------------ cross-system agreement (no gold labels)
def cohen_kappa(pairs: list[tuple[bool, bool]]) -> float | None:
    """Cohen's kappa for two binary raters. None when undefined (no items, or chance agreement is 1)."""
    n = len(pairs)
    if not n:
        return None
    po = sum(a == b for a, b in pairs) / n
    pa, pb = sum(a for a, _ in pairs) / n, sum(b for _, b in pairs) / n
    pe = pa * pb + (1 - pa) * (1 - pb)
    return None if pe == 1 else round((po - pe) / (1 - pe), 4)


def cross_system_agreement(system_results: dict, rule_labels: dict | None = None, diagnostics: dict | None = None) -> dict:
    """Per-system label counts over the full pack and pairwise agreement (raw + Cohen's kappa) on recommended/negative.

    system_results: {name: {response_id: result row with status/labels/position}}. rule_labels: {response_id: labels}
    from the deterministic baseline (counted, and paired like a system)."""
    systems = {n: {rid: v for rid, v in rr.items() if v.get("status") == "succeeded" and v.get("labels")}
               for n, rr in system_results.items()}
    if rule_labels:
        systems = {"rules (baseline)": {rid: {"labels": lab, "position": None} for rid, lab in rule_labels.items()},
                   **systems}
    counts = {}
    for n, rr in systems.items():
        counts[n] = {"succeeded": len(rr), "mentioned": sum(v["labels"]["mentioned"] for v in rr.values()),
                     "recommended": sum(v["labels"]["recommended"] for v in rr.values()),
                     "negative": sum(v["labels"]["negative"] for v in rr.values()),
                     "position": sum(v.get("position") is not None for v in rr.values())}
    pairs = []
    names = list(systems)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            ids = sorted(rid for rid in systems[a] if rid in systems[b]
                         and systems[a][rid]["labels"]["mentioned"] and systems[b][rid]["labels"]["mentioned"])
            row = {"a": a, "b": b, "n": len(ids)}
            for lab in ("recommended", "negative"):
                pr = [(bool(systems[a][r]["labels"][lab]), bool(systems[b][r]["labels"][lab])) for r in ids]
                row[lab] = {"agree": f"{sum(x == y for x, y in pr)}/{len(pr)}", "kappa": cohen_kappa(pr),
                            "disagree_ids": [r for r, (x, y) in zip(ids, pr) if x != y]}
            pairs.append(row)
    return {"counts": counts, "pairs": pairs, "diagnostics": diagnostics or {}}
