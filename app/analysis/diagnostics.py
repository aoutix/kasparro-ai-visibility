"""Diagnostics and remedies, in two stages.

Stage 1 (deterministic): candidate findings from the per-response results, aggregates and the answer text.
Every candidate carries metrics WITH denominators and 1-3 evidence refs whose quotes are copied verbatim from
the responses (checked with find_quote; a quote that is not verbatim is dropped, never repaired).

Candidate types (family in brackets; at most one per family reaches the report):
  generic_invisibility [generic]   Kasparro absent from unbranded (g_*) answers; evidence = verbatim list items
                                   naming other vendors in g_tool_discovery answers
  category_weak / category_strong [generic]  weakest / strongest g_* category by mention rate
  engine_gap [engine_gap]          mention / recommendation gap between engines on unbranded prompts
  head_to_head_loss / _win [h2h]   b_comparison answers whose verdict prefers the named competitor (or Kasparro)
  entity_confusion [entity]        answer prose gives information about the different product "Kaspr" (flag entity_confusion:kaspr)
  negative_characterisation [negative]  evidence-gated negative / doubt labels
  source_mix [source_mix]          domain-class mix (domains-v1) of citations on branded answers
  own_citation_absent / _present [own_citation]
  branded_visibility [branded]     mentions on branded prompts (expected; heavily discounted)

RANKING RULE (transparent formula, no hand-picked winner):
  impact = sum over affected responses of a per-response severity  ( = affected x mean severity )
  The top 3 by impact are chosen, at most one per family; ties broken by type name. There is NO forced
  "win" slot: a win is reported only when its own impact ranks it into the top 3.
  Severities (per affected response) and why:
    1.5  head_to_head_loss / win  - the buyer is already choosing between two named vendors; the verdict is the decision
    1.5  negative_characterisation - an unfavourable statement about Kasparro shown to an interested buyer
    1.5  entity_confusion, kind answered_about_kaspr - asked about Kasparro, the buyer was told about another company
    1.0  entity_confusion, kind kaspr_described_with_kasparro - Kaspr information given next to Kasparro (conflation/hedge)
         (kaspr_citations_only and kaspr_disambiguation_only are reported as context, not counted as affected)
    1.0  generic_invisibility / category_weak - absent from an unbranded discovery answer: not in the consideration set
    gap  engine_gap (0-1, the rate gap) - a between-engine difference, partly noise at these n
    0.3  source_mix - sourcing quality explains HOW Kasparro is described; it is not itself a lost recommendation
    0.4 / 0.3  own_citation absent / present
    0.1 x mention rate  branded_visibility - branded prompts name Kasparro, so a mention is expected, not a win

Stage 2 (narrative): replay/stub -> text templates filled with the metrics (method "template_synthesis").
live/local -> the LLM writes the text with synthesize_v1; output is validated against contracts.Diagnostic /
Remedy and a no-ranking-promise check; on any failure the templates are used and the fallback is flagged.
Evidence and metrics ALWAYS come from stage 1, never from model output.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from string import Template

from pydantic import ValidationError

from app.analysis import domains, rules
from app.analysis.categories import axis_of
from app.analysis.evidence import find_quote
from app.analysis.llm import LLMError
from app.contracts import SYNTHESIS_PROMPT_VERSION, Diagnostic, Remedy

ENGINE_NAMES = {"chatgpt": "ChatGPT", "gemini": "Gemini", "google_ai_mode": "Google AI Mode"}
MIN_DEN = 3
_PROMISE = re.compile(r"\bguarantee|\bwill (rank|appear|be recommended|be mentioned)|\brank(ing)? (#|number |no\.? ?)1\b"
                      r"|\bensure[sd]? (that )?kasparro (is|gets|will)", re.IGNORECASE)

SEVERITY = {"head_to_head": 1.5, "negative": 1.5, "generic_absent": 1.0, "source_mix": 0.3,
            "own_citation_absent": 0.4, "own_citation_present": 0.3, "branded_factor": 0.1}
ENTITY_SEVERITY = {"answered_about_kaspr": 1.5, "kaspr_described_with_kasparro": 1.0}
ENTITY_KINDS = ("answered_about_kaspr", "kaspr_described_with_kasparro", "kaspr_disambiguation_only", "kaspr_citations_only")

# AI-visibility / GEO / AEO vendors, matched word-bounded in answer prose (sources sections removed).
# Deterministic lexicon built from the vendors that appear in the real answers; used for competitor counts on
# unbranded answers (where no model call is made) and to pick verbatim evidence lines.
VENDORS: list[tuple[str, str]] = [
    ("Profound", r"profound"), ("Peec AI", r"peec(?:\.ai| ai)?"), ("Otterly.AI", r"otterly(?:\.ai| ai)?"),
    ("AthenaHQ", r"athena ?hq"), ("Dageno", r"dageno(?: ai)?"), ("Semrush", r"semrush"), ("Ahrefs", r"ahrefs"),
    ("SE Ranking", r"se ranking"), ("Conductor", r"conductor"), ("BrightEdge", r"brightedge"),
    ("HubSpot AEO Grader", r"hubspot(?:'s)? (?:aeo|ai search) grader|hubspot aeo"), ("Writesonic", r"writesonic"),
    ("Geoptie", r"geoptie"), ("Omnia", r"omnia"), ("Gauge", r"gauge"), ("GetCito", r"getcito"), ("Quattr", r"quattr"),
    ("Scrunch", r"scrunch(?: ai)?"), ("Goodie", r"goodie(?: ai)?"), ("Rankscope", r"rankscope"),
    ("Searchable", r"searchable"), ("Trakkr", r"trakkr"), ("AirOps", r"airops"), ("Frase", r"frase"),
    ("Brand24", r"brand24"), ("Mentionlytics", r"mentionlytics"), ("LLMrefs", r"llmrefs"), ("Cognizo", r"cognizo"),
    ("Evertune", r"evertune"), ("Bluefish", r"bluefish"), ("Knowatoa", r"knowatoa"), ("Siftly", r"siftly"),
    ("ZipTie", r"zip ?tie"), ("Rankability", r"rankability"), ("Authoritas", r"authoritas"), ("Yext", r"yext"),
    ("AI-Netra", r"ai-netra"), ("Mentionable", r"mentionable"), ("Keyword.com", r"keyword\.com"),
    ("XFunnel", r"xfunnel"), ("Hall", r"hall ai|usehall"), ("Daydream", r"daydream"), ("Beamtrace", r"beamtrace"),
    ("Cairrot", r"cairrot"), ("Allmo", r"allmo"), ("LLM Pulse", r"llm ?pulse"), ("Radarkit", r"radarkit"),
]
# Case-sensitive for common-word vendors (Gauge, Hall, Conductor, Searchable, Profound, Omnia, Daydream, Frase).
_CASE_SENSITIVE = {"Gauge", "Conductor", "Searchable", "Profound", "Omnia", "Daydream", "Frase", "Bluefish"}
# common-word vendors match only in capitalised form ("Profound", not "a profound shift")
_VENDOR_RE = [(n, re.compile(r"(?<![\w./-])(?:" + (p[0].upper() + p[1:] if n in _CASE_SENSITIVE else p) + r")(?![\w-])",
                             0 if n in _CASE_SENSITIVE else re.IGNORECASE))
              for n, p in VENDORS]

# Head-to-head verdicts (b_comparison). A sentence PREFERS the competitor when it names the competitor from the
# prompt and carries a preference cue, and does not itself prefer Kasparro.
_PREF_CUE = re.compile(r"\blean(?:s|ing)? (?:toward|towards)\b|\bwould (?:choose|pick|go with|recommend)\b|\bi'?d "
                       r"(?:choose|pick|go with|currently lean)\b|\bbetter (?:choice|fit|option|suited)\b|\bstronger\b"
                       r"|\bmore (?:established|mature|proven|robust|comprehensive|visible)\b|\bis (?:likely )?(?:the )?better\b"
                       r"|\bclear (?:winner|edge)\b|\bhas the edge\b|\bover \**kasparro\b", re.IGNORECASE)
_KASPARRO_PREF = re.compile(r"(?:lean(?:s|ing)? (?:toward|towards)|would (?:choose|pick|go with|recommend)|i'?d (?:choose|pick|go with))"
                            r"\W{0,4}kasparro\b|\bkasparro\**\s+(?:is|would be) (?:the )?(?:better|stronger|clear)\b",
                            re.IGNORECASE)
_PROMPT_COMPETITOR = {"profound": "Profound", "otterly": "Otterly.AI", "athenahq": "AthenaHQ", "athena hq": "AthenaHQ",
                      "peec": "Peec AI", "dageno": "Dageno", "semrush": "Semrush", "ahrefs": "Ahrefs", "goodie": "Goodie"}
_MD_LINK = re.compile(r"\[([^\]\n]*)\]\((https?://[^)\s]+)[^)]*\)")


def _en(e):
    return ENGINE_NAMES.get(e, e)


def _pct(r):
    return "n/a" if r["rate"] is None else f"{r['rate'] * 100:.0f}%"


def _frac(r):
    return f"{r['num']} of {r['den']} ({_pct(r)})"


def _ci(r):
    return "" if not r.get("ci95") else f", 95% CI {r['ci95'][0] * 100:.0f}-{r['ci95'][1] * 100:.0f}%"


def _rate_obj(num, den):
    from app.analysis.aggregate import rate
    return rate(num, den)


# ------------------------------------------------------------------------- evidence helpers
def _ref(row, quote, responses):
    resp = responses.get(row["response_id"], {})
    if not quote or len(quote.strip()) < 3:
        return None
    quote = quote.strip()[:400].strip()
    if find_quote(quote, resp.get("answer_text"), resp.get("answer_markdown")) is None:
        return None
    return {"response_id": row["response_id"], "engine": row.get("engine"), "quote": quote}


def _mention_quote(row, responses, label="mentioned", brand_only=False):
    """First evidence quote with this label; with brand_only, only a quote that itself names Kasparro."""
    for e in row.get("evidence") or []:
        if e.get("label") == label and (not brand_only or rules.names_brand(e.get("quote"))):
            return _ref(row, e["quote"], responses)
    return None


def _body(row, responses) -> str:
    resp = responses.get(row["response_id"], {})
    _, text = rules.primary_text(resp.get("answer_text"), resp.get("answer_markdown"))
    return text


def vendors_named(text: str) -> list[str]:
    """Vendors from the lexicon named in the answer prose (sources sections and URLs excluded)."""
    body = rules.body_without_sources(text or "")
    spans = rules.url_spans(body)
    out = []
    for name, rx in _VENDOR_RE:
        if any(not any(a <= m.start() < b for a, b in spans) for m in rx.finditer(body)):
            out.append(name)
    return out


def _vendor_line_quote(row, responses):
    """Verbatim list item (or sentence) that names a lexicon vendor, from an answer that omits Kasparro."""
    text = _body(row, responses)
    items = rules.list_items(text)
    # first pass: an item that LEADS with a vendor name and says something about it; then any item naming one
    ordered = [it for it in items if it["lead"] and len(it["line"]) >= 30
               and any(rx.fullmatch(it["lead"].split(" (")[0].strip()) for _, rx in _VENDOR_RE)] + items
    for it in ordered:
        line = it["line"]
        for name, rx in _VENDOR_RE:
            m = rx.search(line)
            if m:
                if len(line) <= 300:
                    return _ref(row, line, responses)
                p = text.find(line) + m.start()
                return _ref(row, rules.sentence_quote(text, p, p + len(m.group(0))), responses)
    body = rules.body_without_sources(text)
    for name, rx in _VENDOR_RE:
        m = rx.search(body)
        if m:
            p = text.find(body[max(0, m.start() - 40):m.end()]) + min(40, m.start())
            if p >= 0:
                return _ref(row, rules.sentence_quote(text, p, p + len(m.group(0))), responses)
    return None


def _absence_quote(row, responses):
    """Verbatim competitor list item (or competitor line) from an answer that does not mention Kasparro."""
    q = _vendor_line_quote(row, responses)
    if q:
        return q
    text = _body(row, responses)
    comps = [c.lower() for c in row.get("competitors") or []]
    for it in rules.list_items(text):
        if comps and any(c in it["line"].lower() for c in comps):
            return _ref(row, it["line"][:300], responses)
    for ln in text.split("\n"):
        if len(ln.strip()) >= 10:
            return _ref(row, ln.strip()[:300], responses)
    return None


def _take(refs, n=3, diverse_engines=True):
    """First n refs with distinct responses; prefer one per engine first when diverse_engines."""
    refs = [r for r in refs if r]
    out, seen, engs = [], set(), set()
    if diverse_engines:
        for r in refs:
            if r["response_id"] not in seen and r.get("engine") not in engs:
                seen.add(r["response_id"])
                engs.add(r.get("engine"))
                out.append(r)
            if len(out) >= n:
                return out
    for r in refs:
        if r["response_id"] not in seen:
            seen.add(r["response_id"])
            out.append(r)
        if len(out) >= n:
            break
    return out


# ------------------------------------------------------------------------- stage 1
def _ok(rows):
    return [r for r in rows if r["status"] == "succeeded"]


def _rate(rows, lab):
    ok = _ok(rows)
    return _rate_obj(sum(1 for r in ok if r["labels"][lab]), len(ok))


def _engines(rows):
    return sorted({r["engine"] for r in rows if r.get("engine")}, key=str)


def head_to_head(row, responses, prompt_text: str) -> dict:
    """Deterministic verdict of one b_comparison answer: which side its sentences prefer."""
    low = (prompt_text or "").lower()
    comps = sorted({v for k, v in _PROMPT_COMPETITOR.items() if re.search(r"\b" + k + r"\b", low)})
    text = _body(row, responses)
    body = rules.body_without_sources(text)
    comp_rx = [re.compile(r"(?<![\w.])" + re.escape(c.split(".")[0].split(" ")[0]) + r"(?![a-z])", re.IGNORECASE)
               for c in comps]
    comp_pref, kas_pref = [], []
    for m in _PREF_CUE.finditer(body):
        s0, s1 = rules.sentence_around(body, m.start())
        sent = body[s0:s1]
        if _KASPARRO_PREF.search(sent):
            continue
        if any(rx.search(sent) for rx in comp_rx):
            comp_pref.append(rules.sentence_quote(body, m.start(), m.end()))
    for m in _KASPARRO_PREF.finditer(body):
        kas_pref.append(rules.sentence_quote(body, m.start(), m.end()))
    verdict = ("competitor" if comp_pref and not kas_pref else "kasparro" if kas_pref and not comp_pref
               else "split" if comp_pref and kas_pref else "none")
    return {"competitors_in_prompt": comps, "verdict": verdict, "competitor_quotes": comp_pref[:3],
            "kasparro_quotes": kas_pref[:3]}


def _job_link_quotes(row, responses) -> list[str]:
    """Verbatim answer text ending in a markdown link whose target is a job listing (sentence + the link)."""
    text = _body(row, responses)
    body_end = len(rules.body_without_sources(text)) if not rules.sources_spans(text) else rules.sources_spans(text)[0][0]
    out = []
    for m in _MD_LINK.finditer(text):
        if m.start() >= body_end or domains.classify_citation(m.group(2)) != "job_listing":
            continue
        s0, _ = rules.sentence_around(text, max(0, m.start() - 1))
        while s0 < m.start() and text[s0] in " \t":
            s0 += 1
        if m.start() - s0 > 280:
            sp = text.find(" ", m.start() - 280, m.start())
            s0 = sp + 1 if sp != -1 else m.start() - 280
        q = text[s0:m.end()]
        if len(q) > 400:
            q = q[:400]
        if len(q.strip()) >= 3 and q.strip() not in out:
            out.append(q.strip())
    return out


def generate_candidates(agg: dict, rows: list[dict], responses: dict[str, dict],
                        prompts: dict[str, dict] | None = None) -> list[dict]:
    prompts = prompts or {}
    cands: list[dict] = []
    nb = [r for r in rows if not r["branded"]]
    nb_ok = _ok(nb)
    br = [r for r in rows if r["branded"]]

    # A. generic invisibility (unbranded answers without Kasparro)
    absent = [r for r in nb_ok if not r["labels"]["mentioned"]]
    m_all = _rate(nb, "mentioned")
    if absent and (m_all["rate"] or 0) < 0.5:
        per_engine = {e: _rate([r for r in nb if r["engine"] == e], "mentioned") for e in _engines(nb)}
        per_cat = {c: _rate([r for r in nb if r.get("prompt_category") == c], "mentioned")
                   for c in sorted({r.get("prompt_category") or "g_other" for r in nb})}
        vcount: dict[str, dict] = {}
        for r in absent:
            for v in vendors_named(_body(r, responses)):
                d = vcount.setdefault(v, {"name": v, "n_responses": 0, "by_engine": defaultdict(int)})
                d["n_responses"] += 1
                d["by_engine"][r["engine"]] += 1
        top_v = sorted(vcount.values(), key=lambda d: (-d["n_responses"], d["name"]))[:8]
        for d in top_v:
            d["by_engine"] = dict(d["by_engine"])
        heur: dict[str, int] = defaultdict(int)
        for r in absent:
            for c in {c.strip() for c in r.get("competitors") or []}:
                heur[c] += 1
        disc = [r for r in absent if r.get("prompt_category") == "g_tool_discovery"] or absent
        refs = _take(_vendor_line_quote(r, responses) for r in disc)
        if not refs:
            refs = _take(_absence_quote(r, responses) for r in disc)
        if refs:
            cands.append({"family": "generic", "type": "generic_invisibility", "kind": "loss",
                          "severity": SEVERITY["generic_absent"], "affected": len(absent),
                          "metrics": {"segment": "non_branded (g_*)", "mention": m_all,
                                      "recommendation": _rate(nb, "recommended"),
                                      "mention_by_engine": per_engine, "mention_by_category": per_cat,
                                      "absent_answers_naming_a_vendor": _rate_obj(
                                          sum(1 for r in absent if vendors_named(_body(r, responses))), len(absent)),
                                      "top_vendors_named": [{"name": d["name"], "n_responses": d["n_responses"],
                                                             "by_engine": d["by_engine"]} for d in top_v],
                                      "top_competitors_rule_heuristic": [
                                          {"name": n, "n_responses": k} for n, k in
                                          sorted(heur.items(), key=lambda kv: (-kv[1], kv[0].lower()))[:8]],
                                      "competitor_extraction_note": (
                                          "top_vendors_named = deterministic vendor lexicon matched in answer prose; "
                                          "top_competitors_rule_heuristic = rule heuristic on absent answers (no model "
                                          "call is made when Kasparro is absent) and may include non-vendors")},
                          "evidence": refs})

    # B. weakest / strongest unbranded category by mention rate (same family as A)
    cats = {}
    for c in sorted({r.get("prompt_category") or "g_other" for r in nb}):
        rr = _rate([r for r in nb if (r.get("prompt_category") or "g_other") == c], "mentioned")
        if rr["den"] >= MIN_DEN:
            cats[c] = rr
    if cats:
        weakest = min(cats, key=lambda c: (cats[c]["rate"], c))
        w = cats[weakest]
        refs = _take(_absence_quote(r, responses) for r in nb_ok
                     if (r.get("prompt_category") or "g_other") == weakest and not r["labels"]["mentioned"])
        if refs and w["rate"] < 0.5:
            cands.append({"family": "generic", "type": "category_weak", "kind": "loss",
                          "severity": SEVERITY["generic_absent"], "affected": w["den"] - w["num"],
                          "metrics": {"segment": "non_branded", "category": weakest, "mention": w,
                                      "recommendation": _rate([r for r in nb if (r.get("prompt_category") or "g_other") == weakest], "recommended"),
                                      "per_category_mention": cats},
                          "evidence": refs})
        strongest = max(cats, key=lambda c: (cats[c]["rate"], c))
        s = cats[strongest]
        refs = _take(_mention_quote(r, responses, "recommended") or _mention_quote(r, responses) for r in nb_ok
                     if (r.get("prompt_category") or "g_other") == strongest and r["labels"]["mentioned"])
        if refs and s["rate"] > 0 and strongest != weakest:
            cands.append({"family": "generic", "type": "category_strong", "kind": "win",
                          "severity": round(s["rate"], 4), "affected": s["num"],
                          "metrics": {"segment": "non_branded", "category": strongest, "mention": s,
                                      "recommendation": _rate([r for r in nb if (r.get("prompt_category") or "g_other") == strongest], "recommended"),
                                      "per_category_mention": cats},
                          "evidence": refs})

    # C. engine gap on unbranded prompts (mention, recommendation)
    for lab, metric in (("mentioned", "mention"), ("recommended", "recommendation")):
        per = {}
        for e in _engines(nb):
            rr = _rate([r for r in nb if r["engine"] == e], lab)
            if rr["den"] >= MIN_DEN:
                per[e] = rr
        if len(per) < 2:
            continue
        best = max(per, key=lambda e: (per[e]["rate"], e))
        worst = min(per, key=lambda e: (per[e]["rate"], e))
        gap = per[best]["rate"] - per[worst]["rate"]
        if gap < 0.15:
            continue
        by_prompt = {}
        for r in nb_ok:
            by_prompt.setdefault(r["prompt_id"], {})[r["engine"]] = r
        refs = []
        for pid, d in sorted(by_prompt.items(), key=lambda kv: str(kv[0])):
            b, w = d.get(best), d.get(worst)
            if b and w and b["labels"][lab] and not w["labels"][lab]:
                refs.append(_mention_quote(b, responses, "recommended" if lab == "recommended" else "mentioned")
                            or _mention_quote(b, responses))
                refs.append(_absence_quote(w, responses) if not w["labels"]["mentioned"] else _mention_quote(w, responses))
        refs = _take(refs, diverse_engines=False)
        if not refs:
            continue
        cands.append({"family": "engine_gap", "type": f"engine_gap_{metric}", "kind": "loss",
                      "severity": round(gap, 4), "affected": per[worst]["den"] - per[worst]["num"],
                      "metrics": {"segment": "non_branded", "metric": f"{metric}_rate", "best_engine": best,
                                  "worst_engine": worst, "best": per[best], "worst": per[worst],
                                  "per_engine": per, "gap": round(gap, 4)},
                      "evidence": refs})

    # D. head-to-head verdicts on b_comparison prompts
    comp_rows = [r for r in _ok(br) if r.get("prompt_category") == "b_comparison"]
    if comp_rows:
        verdicts = []
        for r in comp_rows:
            v = head_to_head(r, responses, (prompts.get(r.get("prompt_id")) or {}).get("text") or "")
            verdicts.append((r, v))
        losses = [(r, v) for r, v in verdicts if v["verdict"] == "competitor"]
        wins = [(r, v) for r, v in verdicts if v["verdict"] == "kasparro"]
        by_engine = {e: {"comparison_responses": sum(1 for r, _ in verdicts if r["engine"] == e),
                         "competitor_preferred": sum(1 for r, _ in losses if r["engine"] == e),
                         "kasparro_preferred": sum(1 for r, _ in wins if r["engine"] == e)}
                     for e in _engines(comp_rows)}
        base = {"segment": "b_comparison (branded head-to-head prompts)",
                "verdict_counts": {k: sum(1 for _, v in verdicts if v["verdict"] == k)
                                   for k in ("competitor", "kasparro", "split", "none")},
                "by_engine": by_engine,
                "by_competitor": {c: sum(1 for _, v in losses if c in v["competitors_in_prompt"])
                                  for c in sorted({c for _, v in verdicts for c in v["competitors_in_prompt"]})},
                "rule": ("verdict 'competitor' = a sentence names the prompt's competitor with a preference cue "
                         "(lean toward, I'd choose, better fit, stronger, more established...) and no sentence prefers "
                         "Kasparro; 'split' (both) and 'none' are not counted")}
        for kind, typ, sel, qkey in (("loss", "head_to_head_loss", losses, "competitor_quotes"),
                                      ("win", "head_to_head_win", wins, "kasparro_quotes")):
            if not sel:
                continue
            refs = _take(_ref(r, v[qkey][0], responses) for r, v in sel if v[qkey])
            if refs:
                cands.append({"family": "h2h", "type": typ, "kind": kind, "severity": SEVERITY["head_to_head"],
                              "affected": len(sel),
                              "metrics": {**base, "rate": _rate_obj(len(sel), len(verdicts)),
                                          "classifier_recommended_among_these": sum(1 for r, _ in sel if r["labels"]["recommended"]),
                                          "classifier_negative_among_these": sum(1 for r, _ in sel if r["labels"]["negative"]),
                                          "response_ids": [r["response_id"] for r, _ in sel]},
                              "evidence": refs})

    # E. entity confusion with Kaspr (deterministic flag)
    flagged = [r for r in rows if "entity_confusion:kaspr" in (r.get("flags") or [])]
    if flagged:
        def ec(r):
            return (r.get("citations") or {}).get("entity_confusion") or {}
        order = {k: i for i, k in enumerate(ENTITY_KINDS)}
        srt = sorted(flagged, key=lambda r: (order.get(ec(r).get("kind"), 3), str(r.get("prompt_id")), str(r["engine"])))
        refs = _take(_ref(r, (ec(r).get("quotes") or [None])[0], responses) for r in srt)
        if refs:
            weights = [ENTITY_SEVERITY[ec(r)["kind"]] for r in flagged]
            by_engine = {}
            for e in _engines(rows):
                er = [r for r in rows if r["engine"] == e]
                fr = [r for r in flagged if r["engine"] == e]
                by_engine[e] = {"flagged": _rate_obj(len(fr), len(er)),
                                "flagged_branded": _rate_obj(sum(1 for r in fr if r["branded"]), sum(1 for r in er if r["branded"])),
                                "by_kind": {k: sum(1 for r in er if ec(r).get("kind") == k) for k in ENTITY_KINDS},
                                "kaspr_citation_occurrences": sum(ec(r).get("citation_occurrences") or 0 for r in er)}
            cands.append({"family": "entity", "type": "entity_confusion", "kind": "risk",
                          "severity": round(sum(weights) / len(weights), 4), "affected": len(flagged),
                          "metrics": {"segment": "all responses", "flagged": _rate_obj(len(flagged), len(rows)),
                                      "by_engine": by_engine,
                                      "answered_about_kaspr": [{"response_id": r["response_id"], "prompt_id": r.get("prompt_id"),
                                                                "engine": r["engine"]} for r in flagged
                                                               if ec(r).get("kind") == "answered_about_kaspr"],
                                      "context_not_counted": {k: sum(1 for r in rows if ec(r).get("kind") == k)
                                                              for k in ("kaspr_disambiguation_only", "kaspr_citations_only")},
                                      "kind_weights": ENTITY_SEVERITY,
                                      "rule": "kaspr-v2: 'Kaspr' (not followed by a letter) in answer prose that is not a "
                                              "'not/rather than Kaspr' disambiguation; Kaspr pages cited without prose and "
                                              "pure disambiguation are context only; never changes the Kasparro mention label"},
                          "evidence": refs})

    # F. negative / doubt characterisations
    neg_rows = [r for r in _ok(rows) if r["labels"]["negative"]]
    if neg_rows:
        # quotes that name Kasparro first, so a reader sees whom the statement is about; then any negative quote
        refs = _take([_mention_quote(r, responses, "negative", brand_only=True) for r in neg_rows]
                     + [_mention_quote(r, responses, "negative") or _mention_quote(r, responses) for r in neg_rows])
        if refs:
            mentioned = [r for r in _ok(rows) if r["labels"]["mentioned"]]
            cands.append({"family": "negative", "type": "negative_characterisation", "kind": "risk",
                          "severity": SEVERITY["negative"], "affected": len(neg_rows),
                          "metrics": {"negative_among_mentions": _rate_obj(len(neg_rows), len(mentioned)),
                                      "by_engine": {e: sum(1 for r in neg_rows if r["engine"] == e) for e in _engines(neg_rows)},
                                      "by_category": {c: sum(1 for r in neg_rows if r.get("prompt_category") == c)
                                                      for c in sorted({r.get("prompt_category") or "?" for r in neg_rows})},
                                      "branded": sum(1 for r in neg_rows if r["branded"])},
                          "evidence": refs})

    # G. source mix of citations on branded answers (domains-v1)
    mix = (agg.get("citation_domain_classes") or {}).get("branded") or {}
    if mix.get("all") and mix["all"]["total_occurrences"]:
        job_rows = [r for r in br if ((r.get("citations") or {}).get("domain_classes") or {}).get("job_listing")]
        refs = []
        for r in sorted(br, key=lambda r: (str(r.get("prompt_id")), str(r["engine"]))):
            qs = _job_link_quotes(r, responses)
            if qs:
                refs.append(_ref(r, qs[0], responses))
        refs = _take(refs)
        if refs:
            def shares(cell):
                return {k: {"occurrences": v["occurrences"], "unique_urls": v["unique_urls"], "share": v["share"]}
                        for k, v in cell["classes"].items()}
            cands.append({"family": "source_mix", "type": "source_mix", "kind": "risk",
                          "severity": SEVERITY["source_mix"],
                          "affected": len(job_rows),
                          "metrics": {"segment": "branded answers (b_*)", "domain_classes_version": mix and
                                      (agg.get("citation_domain_classes") or {}).get("version"),
                                      "all": {"total_occurrences": mix["all"]["total_occurrences"],
                                              "n_responses": mix["all"]["n_responses"], "classes": shares(mix["all"])},
                                      "by_engine": {e: {"total_occurrences": c["total_occurrences"],
                                                        "n_responses": c["n_responses"], "classes": shares(c)}
                                                    for e, c in mix.items() if e != "all"},
                                      "branded_responses_citing_job_listings": _rate_obj(len(job_rows), len(br)),
                                      "counting_rule": (agg.get("citation_domain_classes") or {}).get("counting_rule")},
                          "evidence": refs})

    # H. own-domain citation among responses that mention Kasparro
    ment = [r for r in _ok(rows) if r["labels"]["mentioned"]]
    if ment:
        own = [r for r in ment if (r.get("citations") or {}).get("own_domain")]
        oc = _rate_obj(len(own), len(ment))
        if not own:
            refs = _take(_mention_quote(r, responses) for r in ment)
            kind, sev, aff, typ = "loss", SEVERITY["own_citation_absent"], len(ment), "own_citation_absent"
        else:
            refs = _take(_mention_quote(r, responses) for r in own)
            kind, sev, aff, typ = "win", SEVERITY["own_citation_present"], len(own), "own_citation_present"
        if refs:
            cands.append({"family": "own_citation", "type": typ, "kind": kind, "severity": sev, "affected": aff,
                          "metrics": {"segment": "responses mentioning Kasparro", "own_citation": oc,
                                      "own_domain_occurrences_all": agg.get("citations", {}).get("own_domain_occurrences")},
                          "evidence": refs})

    # I. branded visibility (expected; heavily discounted, never sold as an unqualified win)
    if _ok(br):
        m, rec = _rate(br, "mentioned"), _rate(br, "recommended")
        refs = _take(_mention_quote(r, responses) for r in _ok(br) if r["labels"]["mentioned"])
        if refs:
            cands.append({"family": "branded", "type": "branded_visibility", "kind": "win",
                          "severity": round(SEVERITY["branded_factor"] * (m["rate"] or 0), 4), "affected": m["num"],
                          "metrics": {"segment": "branded", "mention": m, "recommendation": rec,
                                      "mention_by_engine": {e: _rate([r for r in br if r["engine"] == e], "mentioned")
                                                            for e in _engines(br)},
                                      "note": "branded prompts name Kasparro, so mentions are expected"},
                          "evidence": refs})

    for c in cands:
        c["impact"] = round(c["affected"] * c["severity"], 4)
    cands.sort(key=lambda c: (-c["impact"], c["type"]))
    return cands


def select_top(cands: list[dict], n: int = 3) -> list[dict]:
    """Top n by impact, at most one per family. No forced win slot (see module docstring)."""
    chosen, fams = [], set()
    for c in cands:
        if c["family"] in fams:
            continue
        chosen.append(c)
        fams.add(c["family"])
        if len(chosen) == n:
            break
    for i, c in enumerate(chosen, 1):
        c["id"] = f"D{i}"
    return chosen


# ------------------------------------------------------------------------- templates
def _mix_line(classes: dict, keys=("own", "own_profile", "job_listing", "social_ugc", "review_directory",
                                    "competitor", "namesake")) -> str:
    return ", ".join(f"{k} {classes[k]['occurrences']} ({(classes[k]['share'] or 0) * 100:.0f}%)" for k in keys if k in classes)


def _tmpl_diag(c: dict, synthetic: bool) -> dict:
    m, t = c["metrics"], c["type"]
    pre = "[SYNTHETIC DATA] " if synthetic else ""
    if t == "generic_invisibility":
        mm = m["mention"]
        eng = "; ".join(f"{_en(e)} {_frac(r)}" for e, r in m["mention_by_engine"].items())
        cat = "; ".join(f"{k} {r['num']}/{r['den']}" for k, r in m["mention_by_category"].items())
        tops = ", ".join(f"{d['name']} ({d['n_responses']})" for d in m["top_vendors_named"][:6]) or "none matched"
        title = f"Kasparro is absent from unbranded discovery answers ({mm['num']}/{mm['den']} mention it)"
        pattern = (f"{pre}On the 25 unbranded (g_*) questions Kasparro was mentioned in {_frac(mm)}{_ci(mm)} of successfully "
                   f"analysed answers. By engine: {eng}. By category: {cat}. "
                   f"{_frac(m['absent_answers_naming_a_vendor'])} of the answers without Kasparro name at least one other "
                   f"AI-visibility vendor; most named (answers): {tops}. Vendor counts use a deterministic name lexicon; "
                   "the per-answer competitor list on these answers comes from a rule heuristic (no model call when Kasparro is absent).")
        expl = ("Hypotheses, untested: (1) the pages engines cite for these questions (vendor listicles, comparison posts, "
                "Reddit/LinkedIn threads) do not list Kasparro; (2) positioning mismatch - the dated brand brief says the "
                "public site focuses on D2C brands and product catalogs, while these questions ask about B2B SaaS and "
                "enterprise software; (3) the brand is new (brand snapshot foundingDate 2026), so little third-party coverage exists yet.")
        test = ("For the g_tool_discovery answers, list the cited URLs and check whether any of them mention Kasparro or "
                "would plausibly list it; compare the question wording with how kasparro.com describes its audience; "
                "re-run the same 25 prompts to see whether 0 mentions is stable across runs.")
    elif t in ("head_to_head_loss", "head_to_head_win"):
        r = m["rate"]
        vc = m["verdict_counts"]
        eng = "; ".join(f"{_en(e)} {d['competitor_preferred']}/{d['comparison_responses']} prefer the competitor, "
                        f"{d['kasparro_preferred']} prefer Kasparro" for e, d in m["by_engine"].items())
        if t == "head_to_head_loss":
            title = f"In head-to-head questions engines lean to the named competitor ({r['num']}/{r['den']} answers)"
            pattern = (f"{pre}On the 6 branded comparison prompts (vs Profound, Otterly AI, AthenaHQ, Peec AI, Dageno), "
                       f"{_frac(r)} of answers contain a sentence preferring the named competitor and none preferring "
                       f"Kasparro (verdicts: competitor {vc['competitor']}, Kasparro {vc['kasparro']}, split {vc['split']}, "
                       f"no explicit verdict {vc['none']}). {eng}. Losses by competitor: "
                       + ", ".join(f"{k} {n}" for k, n in m["by_competitor"].items()) + ".")
            expl = ("Hypotheses: the competitors have more public evidence (customer references, reviews, comparison "
                    "pages) for engines to cite, and Kasparro is described as very new; several comparison pages engines "
                    "use are published by vendors themselves. The verdict rule is a deterministic cue match and can "
                    "miss hedged or implicit preferences.")
            test = ("Read the cited sources of these answers and classify which side each supports; check whether "
                    "the reasons given (track record, features, focus) are accurate against dated Kasparro material; "
                    "re-run the 6 comparison prompts to check stability of the verdicts.")
        else:
            title = f"Some head-to-head answers prefer Kasparro ({r['num']}/{r['den']})"
            pattern = (f"{pre}On branded comparison prompts {_frac(r)} of answers contain a sentence preferring Kasparro and "
                       f"none preferring the competitor (verdicts: competitor {vc['competitor']}, Kasparro {vc['kasparro']}, "
                       f"split {vc['split']}, none {vc['none']}). {eng}.")
            expl = "Hypothesis: for these use cases engines found Kasparro-specific strengths in the sources they cite."
            test = "Check the cited sources for each preferring sentence and re-run the prompts to test stability."
    elif t == "entity_confusion":
        f = m["flagged"]
        eng = "; ".join(f"{_en(e)} {d['flagged']['num']}/{d['flagged']['den']} (only about Kaspr "
                        f"{d['by_kind']['answered_about_kaspr']}, Kaspr information next to Kasparro "
                        f"{d['by_kind']['kaspr_described_with_kasparro']})"
                        for e, d in m["by_engine"].items())
        ctx = m["context_not_counted"]
        n_only = len(m["answered_about_kaspr"])
        title = (f"Engines confuse Kasparro with Kaspr, a different product ({f['num']}/{f['den']} answers give Kaspr "
                 f"information; {n_only} answer only about Kaspr)")
        pattern = (f"{pre}{_frac(f)} of all answers give the reader information about \"Kaspr\" (a LinkedIn contact-data "
                   f"tool, kaspr.io) in reply to a question about Kasparro. By engine: {eng}. Answers only about Kaspr "
                   f"are counted as NOT mentioning Kasparro. Not counted here: {ctx['kaspr_disambiguation_only']} answers "
                   f"that only say Kasparro is not Kaspr, and {ctx['kaspr_citations_only']} answers that cite Kaspr pages "
                   "without naming Kaspr.")
        expl = ("Hypothesis: the names differ by a few letters, Kaspr is an established product with many review and help "
                "pages, and Kasparro is new, so retrieval for 'kasparro' queries returns Kaspr pages. Untested.")
        test = ("For the flagged answers, check which query terms/pages led to Kaspr (cited kaspr.io, G2 and review URLs); "
                "check whether Kasparro's own pages and profiles state the name consistently and link to each other; "
                "re-run the branded prompts and compare the flag count.")
    elif t == "negative_characterisation":
        r = m["negative_among_mentions"]
        title = "Answers that mention Kasparro often qualify it with doubt or unfavourable statements"
        pattern = (f"{pre}{r['num']} of {r['den']} responses that mention Kasparro ({_pct(r)}{_ci(r)}) characterise it "
                   f"negatively or with doubt (by engine: {', '.join(f'{_en(e)} {n}' for e, n in m['by_engine'].items())}; "
                   f"by category: {', '.join(f'{k} {n}' for k, n in m['by_category'].items())}).")
        expl = ("Hypothesis: engines find little independent third-party information (reviews, case studies, customer "
                "references) about a 2026 company and say so. The negative label is evidence-gated but can still be a "
                "misreading; see quotes.")
        test = "Check whether independent reviews or case studies about Kasparro exist and are cited; re-read each quoted answer to confirm the label."
    elif t == "source_mix":
        a = m["all"]
        eng = "; ".join(f"{_en(e)} n={d['total_occurrences']}: {_mix_line(d['classes'])}" for e, d in m["by_engine"].items())
        title = "Branded answers are sourced from job listings and social posts more than from kasparro.com"
        pattern = (f"{pre}Of {a['total_occurrences']} citation rows on branded answers ({a['n_responses']} responses), "
                   f"domain classes (domains-v1): {_mix_line(a['classes'])}; other {a['classes']['other']['occurrences']}. "
                   f"kasparro.com accounts for {a['classes']['own']['unique_urls']} unique URL(s). "
                   f"{_frac(m['branded_responses_citing_job_listings'])} branded answers cite a job listing. By engine: {eng}.")
        expl = ("Hypothesis: Kasparro's recruiting posts (bebee, iimjobs, getmereferred, LinkedIn jobs) are among the few "
                "indexed pages that describe the company, so engines use them to describe the product. A citation shows "
                "the page was linked, not that it supports the claim.")
        test = ("Open the cited job listings and check whether the product claims in the answers come from them; "
                "list which questions kasparro.com pages answer directly (pricing model, audience, engines covered).")
    elif t.startswith("engine_gap"):
        metric = m["metric"].replace("_rate", "")
        b, w = m["best"], m["worst"]
        title = f"Lower {metric} rate in {_en(m['worst_engine'])} than {_en(m['best_engine'])} on non-branded prompts"
        pattern = (f"{pre}On non-branded prompts Kasparro's {metric} rate was {_frac(b)}{_ci(b)} in {_en(m['best_engine'])} "
                   f"versus {_frac(w)}{_ci(w)} in {_en(m['worst_engine'])} (gap {m['gap'] * 100:.0f} points). "
                   f"Per engine: " + "; ".join(f"{_en(e)} {_frac(r)}" for e, r in m["per_engine"].items()) + ".")
        expl = (f"Hypothesis: {_en(m['worst_engine'])} draws on different sources than {_en(m['best_engine'])} for these questions, "
                "and those sources may not reference Kasparro. Small denominators mean the gap may partly be noise.")
        test = (f"Compare the citations returned by {_en(m['worst_engine'])} and {_en(m['best_engine'])} on the same prompts; "
                "check whether the sources cited by the stronger engine mention Kasparro, and re-run the prompts to see if the gap persists.")
    elif t == "category_weak":
        mm = m["mention"]
        title = f"Kasparro rarely appears in non-branded '{m['category']}' answers"
        pattern = (f"{pre}In the non-branded '{m['category']}' category Kasparro was mentioned in {_frac(mm)}{_ci(mm)} of successfully "
                   f"analysed responses and recommended in {_frac(m['recommendation'])}. Competing providers are listed instead (see evidence).")
        expl = ("Hypothesis: the pages engines rely on for this kind of question do not list Kasparro, or the question wording does not "
                "match how Kasparro describes its offer. The category rules (cat-v2) are keyword rules.")
        test = ("Inspect the cited sources for these answers for any Kasparro reference; review the prompts in this category to confirm "
                "they are relevant to Kasparro's audit offer before treating this as a gap.")
    elif t == "category_strong":
        mm = m["mention"]
        title = f"Kasparro is most visible in non-branded '{m['category']}' answers"
        pattern = (f"{pre}In the non-branded '{m['category']}' category Kasparro was mentioned in {_frac(mm)}{_ci(mm)} "
                   f"and recommended in {_frac(m['recommendation'])} of successfully analysed responses.")
        expl = "Hypothesis: sources used for these questions already associate Kasparro with this topic. With small n this may be driven by a few prompts."
        test = "Check which cited URLs co-occur with the mentions and whether the same prompts mention Kasparro on a repeat run."
    elif t == "branded_visibility":
        mm = m["mention"]
        title = "Kasparro is mentioned on branded prompts (expected, not a competitive win)"
        pattern = (f"{pre}On prompts that name Kasparro it was mentioned in {_frac(mm)}{_ci(mm)} and recommended in "
                   f"{_frac(m['recommendation'])} of successful responses. Branded prompts name Kasparro, so a mention is expected; "
                   "what matters is how it is described.")
        expl = "Hypothesis: engines can find basic information about Kasparro when asked directly; this says little about discovery."
        test = "Read the branded answers for accuracy against Kasparro's dated reference material and check how many cite kasparro.com."
    elif t == "own_citation_absent":
        r = m["own_citation"]
        title = "kasparro.com is not cited even where Kasparro is mentioned"
        pattern = f"{pre}Of responses that mention Kasparro, {_frac(r)} cite a kasparro.com URL."
        expl = "Hypothesis: engines describe Kasparro from third-party pages, or Kasparro's own pages are not retrieved for these questions."
        test = "Check which URLs are cited next to the mentions and whether kasparro.com pages answer the same questions."
    else:  # own_citation_present
        r = m["own_citation"]
        title = "kasparro.com is cited in some answers that mention Kasparro"
        pattern = f"{pre}Of responses that mention Kasparro, {_frac(r)}{_ci(r)} cite a kasparro.com URL."
        expl = "Hypothesis: Kasparro's own pages are retrievable for these questions. Citation presence does not prove the page supports the claim."
        test = "Open the cited kasparro.com URLs and check that they support what the answer says about Kasparro."
    return {"id": c["id"], "kind": c["kind"], "title": title[:200], "pattern": pattern[:2000],
            "possible_explanation": expl, "evidence_to_test": test,
            "metrics": {**m, "impact": c["impact"], "affected": c["affected"], "severity": c["severity"],
                        "candidate_type": t},
            "evidence": c["evidence"]}


def _validation(c: dict) -> str:
    """Measurable validation step: same prompts, same engines, same versions; metric with its n."""
    m, t = c["metrics"], c["type"]
    same = ("Re-run the same 50 prompts on the same three engines (same capture settings) and re-score with the same "
            "category (cat-v2), domain (domains-v1) and scoring (vis-v1) versions; ")
    if t == "generic_invisibility":
        return same + (f"compare the unbranded mention rate (baseline {m['mention']['num']}/{m['mention']['den']}) per engine "
                       "and per g_ category, reporting numerator/denominator and Wilson 95% intervals. One run is a snapshot: "
                       "a change needs repeat runs before it is attributed to an action.")
    if t.startswith("head_to_head"):
        return same + (f"compare the competitor-preferred verdict count on the 6 b_comparison prompts "
                       f"(baseline {m['rate']['num']}/{m['rate']['den']} answers) by engine and competitor.")
    if t == "entity_confusion":
        return same + (f"compare responses flagged entity_confusion:kaspr (baseline {m['flagged']['num']}/{m['flagged']['den']}) "
                       f"and answers only about Kaspr (baseline {len(m['answered_about_kaspr'])}), plus Kaspr citation rows per engine.")
    if t == "source_mix":
        a = m["all"]["classes"]
        return same + (f"compare the own-domain share of branded citation rows (baseline {a['own']['occurrences']}/"
                       f"{m['all']['total_occurrences']}, {a['own']['unique_urls']} unique URL) and the job_listing share "
                       f"(baseline {a['job_listing']['occurrences']}/{m['all']['total_occurrences']}).")
    if t == "negative_characterisation":
        r = m["negative_among_mentions"]
        return same + f"compare the negative-characterisation rate among mentions (baseline {r['num']}/{r['den']}) with a human check of each quote."
    if t.startswith("engine_gap"):
        return same + f"compare the {m['metric'].replace('_rate', '')} rate per engine on unbranded prompts (n={m['worst']['den']} per engine)."
    if t.startswith("category"):
        return same + f"compare the mention rate in '{m['category']}' (baseline {m['mention']['num']}/{m['mention']['den']})."
    if t == "branded_visibility":
        return same + f"compare branded mention and recommendation rates (n={m['mention']['den']})."
    return same + f"compare the own-domain citation rate among mentions (baseline {m['own_citation']['num']}/{m['own_citation']['den']})."


def _tmpl_remedy(c: dict, priority: int) -> dict:
    t = c["type"]
    m = c["metrics"]
    ev = f"{c['id']}: " + "; ".join(f"{e['response_id']} ({_en(e.get('engine'))})" for e in c["evidence"])
    if t == "generic_invisibility":
        ev += f". Unbranded mention rate {m['mention']['num']}/{m['mention']['den']}."
        action = ("INVESTIGATE first: (1) export the citations of the g_tool_discovery answers and list the third-party "
                  "pages engines rely on (listicles, comparison posts, community threads); check whether Kasparro is absent "
                  "from them, listed inaccurately, or not a fit; (2) compare the audience these questions describe (B2B SaaS, "
                  "enterprise software) with the audience kasparro.com describes (D2C brands and catalogs per the dated brief). "
                  "Only then consider accurate listings or content for the questions where Kasparro is a genuine fit.")
        benefit = "Separates a source-coverage gap Kasparro can act on from a positioning mismatch that makes these questions the wrong target."
        effort, unc = "medium", "High: one snapshot; absence has many possible causes and cited sources have not been opened."
    elif t.startswith("head_to_head"):
        ev += f". Competitor-preferred verdicts {m['rate']['num']}/{m['rate']['den']}."
        action = ("INVESTIGATE the reasons each answer gives for preferring the competitor (track record, features, focus) and "
                  "the sources behind them; correct any inaccurate statement at its source where possible; consider a dated, "
                  "factual comparison page on kasparro.com that states only verifiable differences (no invented claims or results).")
        benefit = "Shows whether the head-to-head losses rest on inaccurate information (correctable) or on real gaps (product/evidence work)."
        effort, unc = "medium", "High: 18 answers, a cue-based verdict rule, and one capture per prompt."
    elif t == "entity_confusion":
        action = ("INVESTIGATE and consider disambiguation: check that 'Kasparro' is spelled consistently on kasparro.com and its "
                  "profiles; the archived homepage Organization schema (reference/brand_snapshot.json, 31 Jul 2026) lists name, url "
                  "and logo but no sameAs links, so consider adding sameAs links to Kasparro's own profiles (e.g. its LinkedIn "
                  "company page, which engines already cite). Google's guidance (REF-GOOGLE-20261027) says no special AI schema "
                  "is required and eligibility does not guarantee inclusion, and it covers Google only: treat this as hygiene "
                  "that may reduce ambiguity, not as a fix.")
        benefit = "May reduce answers about the wrong company; the flag count shows whether it changed anything."
        effort, unc = "low", "Medium: the detection is exact, but the cause (retrieval vs. model spelling correction) is unknown."
    elif t == "source_mix":
        action = ("INVESTIGATE which product facts engines take from job listings and social posts, and check whether "
                  "kasparro.com has crawlable pages that state the same facts first-hand (what it does, for whom, which "
                  "engines it covers, how engagement works). Consider adding such pages only with facts Kasparro can verify.")
        benefit = "Gives engines a first-party source for basic facts, and shows which current claims come from recruiting copy."
        effort, unc = "medium", "High: citation presence does not prove the cited page supplied the claim; pages were not opened."
    elif t == "negative_characterisation":
        action = ("Review each quoted negative statement against Kasparro's dated reference material; where a statement is inaccurate, "
                  "identify which cited source it comes from; where it reflects missing third-party evidence (e.g. no reviews), "
                  "check whether genuine, verifiable client evidence exists that could be published.")
        benefit = "Separates inaccurate characterisations (correctable at source) from accurate ones (a real trust gap)."
        effort, unc = "low", "Medium: labels are evidence-gated but come from one classifier run; a human should confirm each quote."
    elif t.startswith("engine_gap") or t == "category_weak":
        action = ("Investigate before changing anything: export the citations for these responses, list the third-party pages "
                  "engines rely on, and check whether Kasparro is absent from them, listed inaccurately, or not a fit for the question.")
        benefit = "Identifies whether the gap is a source-coverage problem Kasparro can act on, or a relevance mismatch that should be dropped."
        effort, unc = "medium", "High: one snapshot, small denominators, and source support for citations has not been inspected."
    elif t in ("own_citation_absent", "own_citation_present"):
        action = ("Check which kasparro.com pages exist for the questions asked and whether the cited (or uncited) pages state the facts "
                  "engines repeat; fix inaccuracies on Kasparro's own pages first.")
        benefit = "Makes it possible to tell whether answers about Kasparro are grounded in its own pages."
        effort, unc = "low", "Medium: citation presence does not show that the page supports the claim."
    else:  # branded / strong category: protect & verify, not a ranking play
        action = ("Verify the accuracy of how Kasparro is described in these answers against its dated reference material and record "
                  "this as the baseline to monitor; do not treat branded mentions as evidence of discovery visibility.")
        benefit = "Confirms the strength is real and accurately described before it is reported as a win."
        effort, unc = "low", "Medium: few responses; branded prompts inflate visibility by construction."
    return {"id": f"R{priority}", "priority": priority, "addresses": [c["id"]],
            "problem": f"{c['title'] if 'title' in c else c['type']}",
            "supporting_evidence": ev[:2000], "action": action, "expected_benefit": benefit, "effort": effort,
            "uncertainty": unc, "validation_step": _validation(c)[:1000]}


def template_synthesis(chosen: list[dict], synthetic: bool) -> tuple[list[dict], list[dict]]:
    diags = [_tmpl_diag(c, synthetic) for c in chosen]
    rems = []
    for i, (c, d) in enumerate(zip(chosen, diags), 1):
        r = _tmpl_remedy({**c, "title": d["title"]}, i)
        rems.append(r)
    diags = [Diagnostic.model_validate(d).model_dump() for d in diags]
    rems = [Remedy.model_validate(r).model_dump() for r in rems]
    return diags, rems


# ------------------------------------------------------------------------- stage 2 (LLM)
def _llm_synthesis(chosen, synthetic, adapter, run_key):
    from app.analysis.classify import load_prompt
    system, tmpl = load_prompt("synthesize_v1")
    payload = [{"id": c["id"], "kind": c["kind"], "type": c["type"], "metrics": c["metrics"],
                "affected_responses": c["affected"],
                "evidence": [{"response_id": e["response_id"], "engine": e["engine"], "quote": e["quote"]} for e in c["evidence"]]}
               for c in chosen]
    user = Template(tmpl).safe_substitute(
        dataset_note="SYNTHETIC test pack - not real findings about Kasparro" if synthetic else "archived real answers",
        mode=adapter.mode, candidates=json.dumps(payload, indent=1, ensure_ascii=False))
    res = adapter.complete(task="synthesize", key=f"{SYNTHESIS_PROMPT_VERSION}:{run_key}", system=system, user=user)
    s = res.text.strip()
    m = re.match(r"^```(?:json)?\s*\n?(.*?)\n?```$", s, re.DOTALL)
    if m:
        s = m.group(1)
    obj = json.loads(s)
    if not isinstance(obj, dict) or not isinstance(obj.get("diagnostics"), list) or not isinstance(obj.get("remedies"), list):
        raise ValueError("model output is not an object with 'diagnostics' and 'remedies' lists")
    if not all(isinstance(x, dict) for x in obj["diagnostics"] + obj["remedies"]):
        raise ValueError("model output contains a diagnostic or remedy that is not an object")
    by_id = {c["id"]: c for c in chosen}
    tmpl_diags, _ = template_synthesis(chosen, synthetic)
    tmpl_by_id = {d["id"]: d for d in tmpl_diags}
    diags = []
    for d in obj.get("diagnostics", []):
        c = by_id.get(d.get("id"))
        if c is None:
            raise ValueError(f"model returned unknown diagnostic id {d.get('id')!r}")
        merged = {**tmpl_by_id[c["id"]], **{k: d[k] for k in ("title", "pattern", "possible_explanation", "evidence_to_test") if k in d}}
        diags.append(Diagnostic.model_validate(merged).model_dump())
    if {d["id"] for d in diags} != set(by_id):
        raise ValueError("model output does not cover every finding")
    rems = []
    for i, r in enumerate(obj.get("remedies", []), 1):
        r = {**r, "id": f"R{i}", "priority": i}
        if not r.get("addresses") or any(a not in by_id for a in r["addresses"]):
            raise ValueError("remedy addresses unknown finding")
        rems.append(Remedy.model_validate(r).model_dump())
    if len(rems) != len(chosen):
        raise ValueError("expected one remedy per finding")
    text = json.dumps({"d": diags, "r": rems})
    if _PROMISE.search(text):
        raise ValueError("ranking/outcome promise detected in model text")
    if synthetic:
        for d in diags:
            if "synthetic" not in d["pattern"].lower():
                d["pattern"] = "[SYNTHETIC DATA] " + d["pattern"]
    return diags, rems, res


def synthesize(chosen: list[dict], *, synthetic: bool, adapter, run_key: str) -> tuple[list[dict], list[dict], dict]:
    info = {"prompt_version": SYNTHESIS_PROMPT_VERSION, "execution_mode": adapter.mode if adapter else None}
    if not chosen:
        info["method"] = "none"
        return [], [], info
    if adapter is None or adapter.mode in ("replay", "stub"):
        d, r = template_synthesis(chosen, synthetic)
        info["method"] = "template_synthesis"
        return d, r, info
    try:
        d, r, res = _llm_synthesis(chosen, synthetic, adapter, run_key)
        info.update(method="llm", provider=res.provider, model=res.model, latency_ms=res.latency_ms,
                    input_tokens=res.input_tokens, output_tokens=res.output_tokens, attempts=res.attempts)
        return d, r, info
    except (LLMError, ValueError, KeyError, TypeError, AttributeError, ValidationError, json.JSONDecodeError) as e:
        d, r = template_synthesis(chosen, synthetic)
        info.update(method="template_fallback", fallback_reason=f"{type(e).__name__}: {str(e)[:200]}")
        if isinstance(e, LLMError):
            info["error_code"] = e.code
        return d, r, info
