"""Per-response classification: deterministic rules + one LLM call, under explicit evidence policies.

Order for one response:
1. empty answer (both views blank)               -> skipped, reason "empty_answer" (never scored 0)
2. deterministic mention detection (rules.py)    -> `mentioned` is decided here, never by the model
3. NOT mentioned -> DECIDED DESIGN CHOICE: no model call. Kasparro cannot be recommended or negatively
   characterised in an answer that never names it, so the labels are fully determined (absent). This saves
   ~calls on absent answers. Competitors then come from the rule heuristic and the result is flagged
   "competitors_rule_based"; trace says "llm_skipped": "no_mention".
4. mentioned -> model call (prompts/<CLASSIFIER_PROMPT_VERSION with '-' -> '_'>.txt, currently classify_v3), strict parse: strip ```json fences, json.loads, pydantic
   ClassificationOutput. Anything else -> failed "malformed_output" (500-char raw excerpt kept in trace).
   Provider failures -> failed "llm_timeout" / "llm_provider_error" / "llm_budget_exceeded" / "llm_empty_output"
   / "llm_replay_miss". Failed rows have score None.
5. policies (DESIGN.md):
   * every evidence quote must be found verbatim (find_quote) - otherwise dropped, flag "evidence_not_found:<label>";
     quotes located inside suspected prompt-injection lines are dropped, flag "evidence_in_injection_text:<label>";
   * a positive label with no surviving evidence -> false, flag "unsupported_label:<label>";
   * model says recommended/negative but there is no deterministic mention -> false, flag "contradiction:<label>";
   * position only kept when recommended survives; competitors must appear verbatim in the answer.
6. citations summary from supplied citations (incl. domains-v1 classes); vis-v1 components and score; rule
   baseline stored as rule_labels.
7. entity confusion (deterministic, rules.entity_confusion, kaspr-v2): prose that gives Kaspr (a different product)
   information -> flag "entity_confusion:kaspr"; Kaspr pages only cited -> "kaspr_pages_cited"; only a "not Kaspr"
   disambiguation -> "kaspr_disambiguated". citations["entity_confusion"] = {detected, kind, counts, quotes}.
   It never changes `mentioned`: an answer only about Kaspr stays mentioned=false.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from string import Template

from pydantic import ValidationError

from app.analysis import rules, scoring
from app.analysis.categories import explain_category
from app.analysis.evidence import find_quote
from app.analysis.llm import LLMError
from app.contracts import CLASSIFIER_PROMPT_VERSION, ClassificationOutput, ResponseResult

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"
CLASSIFY_PROMPT_NAME = CLASSIFIER_PROMPT_VERSION.replace("-", "_")   # "classify-v3" -> prompts/classify_v3.txt
_FENCE = re.compile(r"^\s*```(?:json|JSON)?\s*\n?(.*?)\n?\s*```\s*$", re.DOTALL)
_ERR_REASON = {"timeout": "llm_timeout", "provider_error": "llm_provider_error", "replay_miss": "llm_replay_miss",
               "budget_exceeded": "llm_budget_exceeded", "empty_output": "llm_empty_output"}


def load_prompt(name: str) -> tuple[str, str]:
    """Return (system, user_template) from prompts/<name>.txt split on '### SYSTEM' / '### USER'."""
    raw = (PROMPTS_DIR / f"{name}.txt").read_text()
    _, _, rest = raw.partition("### SYSTEM")
    system, _, user = rest.partition("### USER")
    return system.strip(), user.strip()


def prompt_sha(name: str) -> str:
    return hashlib.sha256((PROMPTS_DIR / f"{name}.txt").read_bytes()).hexdigest()[:16]


def answer_hash(answer_text: str | None, answer_markdown: str | None) -> str:
    return hashlib.sha256(f"{answer_text or ''}\x00{answer_markdown or ''}".encode("utf-8")).hexdigest()[:12]


def replay_key(response: dict) -> str:
    """Stable cache key: prompt version + response id + content hash (content change -> replay miss, not a stale answer)."""
    return f"{CLASSIFIER_PROMPT_VERSION}:{response['response_id']}:{answer_hash(response.get('answer_text'), response.get('answer_markdown'))}"


def parse_classification(text: str) -> ClassificationOutput:
    """Strict parse. Raises ValueError on anything that is not exactly one valid ClassificationOutput object."""
    s = (text or "").strip()
    m = _FENCE.match(s)
    if m:
        s = m.group(1).strip()
    try:
        obj = json.loads(s)
    except json.JSONDecodeError as e:
        raise ValueError(f"invalid JSON: {e.msg}") from None
    if not isinstance(obj, dict):
        raise ValueError("output is not a JSON object")
    try:
        return ClassificationOutput.model_validate(obj)
    except ValidationError as e:
        raise ValueError(f"schema mismatch: {e.error_count()} error(s): " +
                         "; ".join(f"{'.'.join(map(str, er['loc']))}: {er['type']}" for er in e.errors()[:5])) from None


_CUT = "\n[...omitted by analyser...]\n"


def _truncate_keep_mentions(answer: str, budget: int, window: int = 1200) -> str:
    """Fit `answer` into `budget` chars keeping the head AND verbatim windows around every brand mention,
    so a recommendation late in a very long answer is still visible to the model (flagged input_truncated)."""
    spans = []
    for m in rules._detect_in("x", answer):
        a, b = max(0, m["start"] - window), min(len(answer), m["end"] + window)
        if spans and a <= spans[-1][1]:
            spans[-1] = (spans[-1][0], b)
        else:
            spans.append((a, b))
    win_total = sum(b - a + len(_CUT) for a, b in spans)
    head_len = max(0, budget - win_total)
    parts, pos = [answer[:head_len]], head_len
    used = head_len
    for a, b in spans:
        a = max(a, pos)
        if a >= b:
            continue
        take = min(b - a, max(0, budget - used - len(_CUT)))
        if take <= 0:
            break
        if a > pos:
            parts.append(_CUT)
            used += len(_CUT)
        parts.append(answer[a:a + take])
        used += take
        pos = a + take
    if pos < len(answer):
        parts.append(_CUT.rstrip("\n"))
    return "".join(parts)


_DELIM = re.compile(r"<(\s*/?\s*)(answer|question)(\s*)>", re.IGNORECASE)


def neutralise_delimiters(text: str) -> str:
    """'</ANSWER >' -> '&lt;/ANSWER &gt;': the prompt's <answer>/<question> tags can only come from the template."""
    return _DELIM.sub(lambda m: f"&lt;{m.group(1)}{m.group(2)}{m.group(3)}&gt;", text)


def build_classify_messages(response: dict, prompt: dict | None, mentions: list[dict], max_chars: int) -> tuple[str, str, bool]:
    system, tmpl = load_prompt(CLASSIFY_PROMPT_NAME)
    field, answer = rules.primary_text(response.get("answer_text"), response.get("answer_markdown"))
    # Neutralise our own delimiters (any case, any spacing) inside untrusted text, so it cannot close the data block.
    answer = neutralise_delimiters(answer)
    snippets = "\n".join(f"- {json.dumps(m['snippet'], ensure_ascii=False)}" for m in mentions[:5]) or "- (none)"
    question = neutralise_delimiters((prompt or {}).get("text") or "(prompt text unavailable)")
    budget = max(1000, max_chars - len(system) - len(tmpl) - len(question) - len(snippets) - 200)
    truncated = len(answer) > budget
    if truncated:
        answer = _truncate_keep_mentions(answer, budget)
    user = Template(tmpl).safe_substitute(
        prompt_id=(prompt or {}).get("prompt_id", response.get("prompt_id", "?")),
        question=question,
        mention_summary=f"Kasparro mentioned {len(mentions)} time(s) in visible prose" if mentions else "Kasparro not mentioned",
        mention_snippets=snippets,
        engine=response.get("engine", "?"),
        answer=answer,
    )
    return system, user, truncated


def _verify(spans, response, injection_spans, field_primary, flags, source):
    out = []
    for sp in spans:
        loc = find_quote(sp["quote"], response.get("answer_text"), response.get("answer_markdown"))
        if loc is None:
            flags.append(f"evidence_not_found:{sp['label']}")
            continue
        if loc["field"] == field_primary and any(a <= loc["start"] < b for a, b in injection_spans):
            flags.append(f"evidence_in_injection_text:{sp['label']}")
            continue
        out.append({"label": sp["label"], "quote": sp["quote"], **loc, "source": source})
    return out


def classify_response(*, run_id: str, response: dict, prompt: dict | None, citations: list[dict],
                      adapter, settings, skip_absent: bool = True) -> dict:
    """Classify one response. Returns a dict valid against contracts.ResponseResult."""
    rid = response["response_id"]
    cat = explain_category((prompt or {}).get("text"))
    at, md = response.get("answer_text"), response.get("answer_markdown")
    csum = rules.citation_summary(citations)
    base_trace = {"execution_mode": adapter.mode, "provider": adapter.provider, "model": adapter.model,
                  "prompt_version": CLASSIFIER_PROMPT_VERSION, "category_rule": cat["pattern"],
                  "llm_called": False, "attempts": 0, "latency_ms": 0, "input_tokens": None, "output_tokens": None}
    result = {"run_id": run_id, "response_id": rid, "prompt_category": cat["category"], "citations": csum,
              "competitors": [], "evidence": [], "flags": [], "trace": base_trace}

    if not (at or "").strip() and not (md or "").strip():
        result.update(status="skipped", reason="empty_answer", labels=None, components=None, score=None)
        base_trace["llm_skipped"] = "empty_answer"
        return ResponseResult.model_validate(result).model_dump()

    rule = rules.rule_classify(at, md, citations)
    result["rule_labels"] = rule["labels"]
    base_trace["rule_baseline"] = {"position": rule["position"], "competitors": rule["competitors"][:20]}
    mentions = rules.detect_mentions(at, md)
    field_primary, primary = rules.primary_text(at, md)
    inj = rules.injection_lines(primary)
    flags: list[str] = []
    if inj:
        flags.append("possible_prompt_injection")
    ec = rules.entity_confusion(at, md, citations, bool(mentions))
    result["citations"] = {**csum, "entity_confusion": ec}
    if ec["detected"]:
        flags.append("entity_confusion:kaspr")
    elif ec["kind"] == "kaspr_citations_only":
        flags.append("kaspr_pages_cited")
    elif ec["kind"] == "kaspr_disambiguation_only":
        flags.append("kaspr_disambiguated")
    mention_ev = [{"label": "mentioned", "quote": m["snippet"]} for m in mentions[:3]]
    evidence = _verify(mention_ev, response, [], field_primary, flags, "rules")
    mentioned = bool(mentions)

    if not mentioned and skip_absent:
        labels = {"absent": True, "mentioned": False, "recommended": False, "negative": False}
        comps = rule["competitors"]
        flags.append("competitors_rule_based")
        base_trace["llm_skipped"] = "no_mention"
        comp = scoring.compute_components(labels, None, csum["own_domain"])
        result.update(status="succeeded", reason=None, labels=labels, position=None, competitors=comps,
                      components=comp, score=scoring.compute_score(comp), evidence=evidence, flags=flags)
        return ResponseResult.model_validate(result).model_dump()

    system, user, truncated = build_classify_messages(response, prompt, mentions, settings.llm_max_input_chars)
    if truncated:
        flags.append("input_truncated")
    key = replay_key(response)
    base_trace.update(llm_called=True, replay_key=key)
    try:
        res = adapter.complete(task="classify", key=key, system=system, user=user)
    except LLMError as e:
        base_trace.update(error_code=e.code, error=str(e)[:300], attempts=e.attempts, **getattr(e, "extra", {}))
        result.update(status="failed", reason=_ERR_REASON.get(e.code, "llm_provider_error"), labels=None,
                      components=None, score=None, flags=flags, evidence=evidence)
        return ResponseResult.model_validate(result).model_dump()
    t = res.trace()
    t.pop("execution_mode", None)
    base_trace.update(t)
    base_trace["execution_mode"] = adapter.mode
    base_trace["raw_output_excerpt"] = (res.text or "")[:500]
    if res.truncated and "input_truncated" not in flags:
        flags.append("input_truncated")
    try:
        out = parse_classification(res.text)
    except ValueError as e:
        base_trace["parse_error"] = str(e)[:300]
        result.update(status="failed", reason="malformed_output", labels=None, components=None, score=None,
                      flags=flags, evidence=evidence)
        return ResponseResult.model_validate(result).model_dump()

    llm_ev = _verify([e.model_dump() for e in out.evidence], response, inj, field_primary, flags, "llm")
    recommended, negative, position = out.kasparro_recommended, out.kasparro_negative, out.recommendation_position
    for label in ("recommended", "negative"):
        claimed = recommended if label == "recommended" else negative
        if not claimed:
            continue
        if not mentioned:
            flags.append(f"contradiction:{label}")
            ok = False
        else:
            support = {"recommended": ("recommended", "position"), "negative": ("negative",)}[label]
            ok = any(e["label"] in support for e in llm_ev)
            if not ok:
                flags.append(f"unsupported_label:{label}")
        if not ok:
            if label == "recommended":
                recommended = False
            else:
                negative = False
    if "contradiction:recommended" in flags or "contradiction:negative" in flags:
        flags.append("contradiction")
    if position is not None and not recommended:
        flags.append("position_dropped_not_recommended")
        position = None
    if recommended and position is None:
        flags.append("position_unknown")

    comps, seen = [], set()
    for name in out.competitors:
        n = name.strip()
        if not n or "kasparro" in n.lower() or n.lower() in seen:
            continue
        if find_quote(n, at, md) is None:
            flags.append("competitor_not_found")
            continue
        if any(a <= (primary.lower().find(n.lower())) < b for a, b in inj):
            flags.append("competitor_in_injection_text")
            continue
        seen.add(n.lower())
        comps.append(n)

    labels = {"absent": not mentioned, "mentioned": mentioned, "recommended": recommended, "negative": negative}
    comp = scoring.compute_components(labels, position, csum["own_domain"])
    base_trace["llm_labels_raw"] = {"recommended": out.kasparro_recommended, "negative": out.kasparro_negative,
                                    "position": out.recommendation_position}
    base_trace["rationale"] = out.rationale[:300]
    result.update(status="succeeded", reason=None, labels=labels, position=position, competitors=comps[:40],
                  components=comp, score=scoring.compute_score(comp), evidence=evidence + llm_ev,
                  flags=sorted(set(flags), key=flags.index))
    return ResponseResult.model_validate(result).model_dump()
