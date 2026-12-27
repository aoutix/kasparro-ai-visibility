"""Deterministic aggregation over per-response results. No model involvement.

Denominators:
* n_eligible = every response in the dataset segment (succeeded + failed + skipped);
* every rate is computed over SUCCEEDED results only (failed/skipped are counted, listed, never zero-filled);
* mean_score is over succeeded results only.
Rates carry {"num","den","rate","ci95":[lo,hi]} with a Wilson 95% interval (rate/ci None when den == 0).
"""
from __future__ import annotations

import math
from collections import defaultdict
from itertools import combinations

from app.analysis import domains as _domains
from app.analysis.categories import axis_of, is_branded

ENGINES = ("chatgpt", "gemini", "google_ai_mode")
Z95 = 1.959963984540054


def wilson(num: int, den: int, z: float = Z95) -> list[float] | None:
    if den <= 0:
        return None
    p = num / den
    denom = 1 + z * z / den
    centre = (p + z * z / (2 * den)) / denom
    half = z * math.sqrt(p * (1 - p) / den + z * z / (4 * den * den)) / denom
    return [round(max(0.0, centre - half), 4), round(min(1.0, centre + half), 4)]


def rate(num: int, den: int) -> dict:
    return {"num": num, "den": den, "rate": round(num / den, 4) if den else None, "ci95": wilson(num, den)}


def segment_stats(rows: list[dict]) -> dict:
    ok = [r for r in rows if r["status"] == "succeeded"]
    den = len(ok)

    def count(pred):
        return sum(1 for r in ok if pred(r))

    scores = [r["score"] for r in ok if r.get("score") is not None]
    return {
        "n_eligible": len(rows),
        "n_succeeded": den,
        "n_failed": sum(1 for r in rows if r["status"] == "failed"),
        "n_skipped": sum(1 for r in rows if r["status"] == "skipped"),
        "mean_score": round(sum(scores) / len(scores), 2) if scores else None,
        "rates": {
            "mention": rate(count(lambda r: r["labels"]["mentioned"]), den),
            "recommendation": rate(count(lambda r: r["labels"]["recommended"]), den),
            "negative": rate(count(lambda r: r["labels"]["negative"]), den),
            "own_citation": rate(count(lambda r: (r.get("citations") or {}).get("own_domain")), den),
        },
    }


def _group(rows, keyf):
    g = defaultdict(list)
    for r in rows:
        g[keyf(r)].append(r)
    return {k: segment_stats(v) for k, v in sorted(g.items())}


def enrich(results: list[dict], responses: dict[str, dict], prompts: dict[str, dict]) -> list[dict]:
    """Attach engine / prompt_id / branded to each result (copies)."""
    out = []
    for r in results:
        resp = responses.get(r["response_id"], {})
        pid = resp.get("prompt_id")
        ptxt = (prompts.get(pid) or {}).get("text")
        cat = r.get("prompt_category")
        # branded axis comes from the category prefix (b_/g_); prompt text only when no category was assigned
        branded = axis_of(cat) == "branded" if cat else is_branded(ptxt)
        out.append({**r, "engine": resp.get("engine"), "prompt_id": pid, "branded": branded})
    return out


def same_prompt(rows: list[dict]) -> dict:
    """Agreement across engines on the same prompt. One answer per (prompt, engine) is compared: if a pack holds
    several, the first by response_id is used and the others are counted in `extra_answers_ignored` (never silent)."""
    by_prompt = defaultdict(dict)
    cats = {}
    extra = []
    for r in sorted(rows, key=lambda x: str(x["response_id"])):
        if r["engine"] in by_prompt[r["prompt_id"]]:
            extra.append(r["response_id"])
            continue
        by_prompt[r["prompt_id"]][r["engine"]] = r
        cats[r["prompt_id"]] = r.get("prompt_category")
    per_prompt = []
    summ = {"mention": {"all": 0, "some": 0, "none": 0}, "recommendation": {"all": 0, "some": 0, "none": 0}}
    n_complete = 0
    pair = {f"{a}|{b}": {"both_succeeded": 0, "agree_mention": 0, "agree_recommendation": 0} for a, b in combinations(ENGINES, 2)}
    for pid in sorted(by_prompt, key=str):
        engines = by_prompt[pid]
        entry = {"prompt_id": pid, "category": cats.get(pid), "engines": {}}
        for e, r in sorted(engines.items(), key=lambda kv: str(kv[0])):
            ok = r["status"] == "succeeded"
            entry["engines"][e] = {"status": r["status"],
                                   "mentioned": r["labels"]["mentioned"] if ok else None,
                                   "recommended": r["labels"]["recommended"] if ok else None}
        oks = [r for r in engines.values() if r["status"] == "succeeded"]
        if len(oks) == len(ENGINES) and all(e in engines for e in ENGINES):
            n_complete += 1
            for lab, key in (("mentioned", "mention"), ("recommended", "recommendation")):
                k = sum(1 for r in oks if r["labels"][lab])
                summ[key]["all" if k == len(oks) else "none" if k == 0 else "some"] += 1
        for a, b in combinations(ENGINES, 2):
            ra, rb = engines.get(a), engines.get(b)
            if ra and rb and ra["status"] == rb["status"] == "succeeded":
                p = pair[f"{a}|{b}"]
                p["both_succeeded"] += 1
                p["agree_mention"] += ra["labels"]["mentioned"] == rb["labels"]["mentioned"]
                p["agree_recommendation"] += ra["labels"]["recommended"] == rb["labels"]["recommended"]
        per_prompt.append(entry)
    for p in pair.values():
        n = p["both_succeeded"]
        p["mention_agreement"] = round(p["agree_mention"] / n, 4) if n else None
        p["recommendation_agreement"] = round(p["agree_recommendation"] / n, 4) if n else None
    return {"n_prompts": len(by_prompt), "n_prompts_all_engines_succeeded": n_complete,
            "extra_answers_ignored": {"n": len(extra), "response_ids": extra[:50]},
            "summary": summ, "pairwise_agreement": pair, "per_prompt": per_prompt}


def competitors(rows: list[dict], top: int = 25) -> dict:
    ok = [r for r in rows if r["status"] == "succeeded"]
    names: dict[str, dict] = {}
    for r in ok:
        seen = set()
        for c in r.get("competitors") or []:
            k = c.strip().lower()
            if not k or k in seen:
                continue
            seen.add(k)
            d = names.setdefault(k, {"name": c.strip(), "n_responses": 0, "with_kasparro_mention": 0,
                                     "nonbranded_kasparro_absent": 0, "by_engine": defaultdict(int)})
            d["n_responses"] += 1
            d["by_engine"][r["engine"]] += 1
            if r["labels"]["mentioned"]:
                d["with_kasparro_mention"] += 1
            elif not r["branded"]:
                d["nonbranded_kasparro_absent"] += 1
    ranked = sorted(names.values(), key=lambda d: (-d["n_responses"], d["name"].lower()))
    for d in ranked:
        d["by_engine"] = dict(d["by_engine"])
    return {"n_succeeded_responses": len(ok), "n_distinct": len(ranked),
            "n_rule_based_responses": sum(1 for r in ok if "competitors_rule_based" in (r.get("flags") or [])),
            "top": ranked[:top]}


def citation_stats(rows: list[dict], citations_by_response: dict[str, list[dict]]) -> dict:
    total = 0
    url_responses: dict[str, set] = defaultdict(set)
    domain_occ: dict[str, int] = defaultdict(int)
    domain_resp: dict[str, set] = defaultdict(set)
    own_occ = 0
    own_resp = set()
    from app.analysis.rules import is_own_domain
    unique_within = 0
    for r in rows:
        cits = citations_by_response.get(r["response_id"], [])
        total += len(cits)
        unique_within += len({c.get("normalized_url") or c.get("url") for c in cits})
        for c in cits:
            u = c.get("normalized_url") or c.get("url")
            url_responses[u].add(r["response_id"])
            d = (c.get("domain") or "").lower()
            domain_occ[d] += 1
            domain_resp[d].add(r["response_id"])
            if is_own_domain(d):
                own_occ += 1
                own_resp.add(r["response_id"])
    reused = {u: len(s) for u, s in url_responses.items() if len(s) > 1}
    top_domains = sorted(domain_occ, key=lambda d: (-domain_occ[d], d))[:15]
    return {
        "total_occurrences": total,
        "unique_urls": len(url_responses),
        "sum_unique_urls_per_response": unique_within,
        "urls_reused_across_responses": len(reused),
        "top_reused_urls": [{"url": u, "n_responses": n} for u, n in sorted(reused.items(), key=lambda kv: (-kv[1], kv[0]))[:10]],
        "own_domain_occurrences": own_occ,
        "own_domain_responses": len(own_resp),
        "top_domains": [{"domain": d, "occurrences": domain_occ[d], "n_responses": len(domain_resp[d])} for d in top_domains],
        "counting_rule": "occurrences = supplied citation rows; unique = distinct normalized_url; reuse = same normalized_url in >1 response",
    }


def domain_class_mix(rows: list[dict], citations_by_response: dict[str, list[dict]]) -> dict:
    """Citation domain-class mix (domains-v1) by segment (branded / non_branded) x engine, plus segment totals.

    occurrences = citation rows; unique_urls = distinct normalized_url within the cell. Every response in the
    segment is counted (citations are supplied input, independent of classification success)."""
    cells: dict[tuple, dict] = {}
    for r in rows:
        seg = "branded" if r["branded"] else "non_branded"
        for key in ((seg, r["engine"] or "unknown"), (seg, "all")):
            cell = cells.setdefault(key, {"responses": set(), "occ": defaultdict(int), "urls": defaultdict(set)})
            cell["responses"].add(r["response_id"])
            for c in citations_by_response.get(r["response_id"], []):
                cls = _domains.classify_citation(c.get("url"), c.get("domain"))
                cell["occ"][cls] += 1
                cell["urls"][cls].add(c.get("normalized_url") or c.get("url"))
    out: dict = {"version": _domains.DOMAIN_CLASSES_VERSION, "classes": list(_domains.CLASSES),
                 "counting_rule": "occurrences = citation rows; unique_urls = distinct normalized_url in the cell; "
                                  "share = class occurrences / all occurrences in the cell"}
    for (seg, eng), cell in sorted(cells.items()):
        total = sum(cell["occ"].values())
        out.setdefault(seg, {})[eng] = {
            "n_responses": len(cell["responses"]), "total_occurrences": total,
            "classes": {k: {"occurrences": cell["occ"].get(k, 0), "unique_urls": len(cell["urls"].get(k, ())),
                            "share": round(cell["occ"].get(k, 0) / total, 4) if total else None}
                        for k in _domains.CLASSES}}
    return out


def entity_confusion_stats(rows: list[dict]) -> dict:
    """Responses carrying the deterministic Kaspr flag, by engine and segment (denominator = all responses)."""
    out: dict = {"by_engine": {}, "note": "flag entity_confusion:kaspr (kaspr-v2) = the answer prose gives Kaspr information "
                                         "(answered_about_kaspr or kaspr_described_with_kasparro); by_kind also counts "
                                         "kaspr_disambiguation_only and kaspr_citations_only, which are not confusion"}
    for e in sorted({r["engine"] or "unknown" for r in rows}):
        er = [r for r in rows if (r["engine"] or "unknown") == e]
        kinds = defaultdict(int)
        for r in er:
            k = ((r.get("citations") or {}).get("entity_confusion") or {}).get("kind")
            if k:
                kinds[k] += 1
        out["by_engine"][e] = {
            "flagged": rate(sum(1 for r in er if "entity_confusion:kaspr" in (r.get("flags") or [])), len(er)),
            "flagged_branded": rate(sum(1 for r in er if r["branded"] and "entity_confusion:kaspr" in (r.get("flags") or [])),
                                    sum(1 for r in er if r["branded"])),
            "by_kind": dict(sorted(kinds.items()))}
    out["total_flagged"] = sum(1 for r in rows if "entity_confusion:kaspr" in (r.get("flags") or []))
    out["n_responses"] = len(rows)
    return out


def compute_aggregates(results: list[dict], responses: dict[str, dict], prompts: dict[str, dict],
                       citations_by_response: dict[str, list[dict]]) -> dict:
    rows = enrich(results, responses, prompts)
    return {
        "overall": segment_stats(rows),
        "by_engine": _group(rows, lambda r: r["engine"] or "unknown"),
        "by_category": _group(rows, lambda r: r.get("prompt_category") or "other"),
        "by_engine_category": {f"{e}|{c}": v for (e, c), v in
                               _group(rows, lambda r: (r["engine"] or "unknown", r.get("prompt_category") or "other")).items()},
        "branded_vs_nonbranded": _group(rows, lambda r: "branded" if r["branded"] else "non_branded"),
        "same_prompt": same_prompt(rows),
        "competitors": competitors(rows),
        "citations": citation_stats(rows, citations_by_response),
        "citation_domain_classes": domain_class_mix(rows, citations_by_response),
        "entity_confusion": entity_confusion_stats(rows),
    }
