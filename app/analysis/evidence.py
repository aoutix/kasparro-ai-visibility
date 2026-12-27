"""Evidence location and report-evidence validation.

`find_quote` decides whether a quote is genuinely present in a response. Matching is tried in
increasing order of leniency and the result says which one succeeded:

1. exact substring of answer_text, then of answer_markdown            -> {"field", "start"}
2. whitespace-collapsed + case-folded match                           -> {..., "normalised": True}
3. (answer_markdown only) markdown emphasis/link syntax stripped from
   both the quote and the markdown, then normalised as in 2           -> {..., "normalised": True, "markdown_stripped": True}

For 2 and 3 a character map is kept while normalising, so "start" is still an offset into the
ORIGINAL field string (the position where the matched region begins), plus "end" (exclusive).
Nothing fuzzier than that is accepted: a paraphrase is not evidence.
"""
from __future__ import annotations

import json
import re

_WS = re.compile(r"\s+")
_MD_LINK = re.compile(r"!?\[([^\]\n]*)\]\(([^)\n]*)\)")
_MD_EMPH_CHARS = set("*`")


def _normalise_with_map(s: str) -> tuple[str, list[int]]:
    """Collapse whitespace runs to one space, lower-case; map[i] = index in `s` of normalised char i."""
    out: list[str] = []
    idx: list[int] = []
    prev_space = True  # also strips leading whitespace
    for i, ch in enumerate(s):
        if ch.isspace():
            if not prev_space:
                out.append(" ")
                idx.append(i)
            prev_space = True
            continue
        prev_space = False
        low = ch.lower()
        for c in low:
            out.append(c)
            idx.append(i)
    # strip trailing space
    while out and out[-1] == " ":
        out.pop()
        idx.pop()
    return "".join(out), idx


def _strip_markdown_with_map(s: str) -> tuple[str, list[int]]:
    """Remove link targets ([text](url) -> text), images, '*', '`', '__' and leading '#'s; keep a char map."""
    out: list[str] = []
    idx: list[int] = []
    i = 0
    n = len(s)
    while i < n:
        m = _MD_LINK.match(s, i)
        if m:
            start = m.start(1)
            for j, ch in enumerate(m.group(1)):
                if ch in _MD_EMPH_CHARS:
                    continue
                out.append(ch)
                idx.append(start + j)
            i = m.end()
            continue
        ch = s[i]
        if ch in _MD_EMPH_CHARS:
            i += 1
            continue
        if ch == "_" and i + 1 < n and s[i + 1] == "_":
            i += 2
            continue
        if ch == "#" and (i == 0 or s[i - 1] == "\n"):
            while i < n and s[i] == "#":
                i += 1
            continue
        out.append(ch)
        idx.append(i)
        i += 1
    return "".join(out), idx


def _strip_md(s: str) -> str:
    return _strip_markdown_with_map(s)[0]


def _norm(s: str) -> str:
    return _normalise_with_map(s)[0]


def find_quote(quote: str, answer_text: str | None, answer_markdown: str | None) -> dict | None:
    """Locate `quote` in the response. Returns {"field","start","end"[,"normalised"][,"markdown_stripped"]} or None."""
    if not quote or not quote.strip():
        return None
    fields = [("answer_text", answer_text), ("answer_markdown", answer_markdown)]
    for name, text in fields:
        if text:
            pos = text.find(quote)
            if pos >= 0:
                return {"field": name, "start": pos, "end": pos + len(quote)}
    nq = _norm(quote)
    if not nq:
        return None
    for name, text in fields:
        if text:
            nt, mp = _normalise_with_map(text)
            pos = nt.find(nq)
            if pos >= 0:
                return {"field": name, "start": mp[pos], "end": mp[pos + len(nq) - 1] + 1, "normalised": True}
    if answer_markdown:
        stripped, smap = _strip_markdown_with_map(answer_markdown)
        nt, nmap = _normalise_with_map(stripped)
        nq2 = _norm(_strip_md(quote))
        if nq2:
            pos = nt.find(nq2)
            if pos >= 0:
                s0 = smap[nmap[pos]]
                s1 = smap[nmap[pos + len(nq2) - 1]] + 1
                return {"field": "answer_markdown", "start": s0, "end": s1, "normalised": True, "markdown_stripped": True}
    return None


MIN_QUOTE_CHARS = 20


def validate_report_evidence(conn, run_id: str, content: dict) -> list[dict]:
    """Check every diagnostic evidence ref and every remedy reference in a report content dict.

    Problems are returned as [{"path","code","message"}]; [] means the evidence is valid.
    Codes: unknown_run, unknown_response (not in the run's dataset), quote_not_found, quote_too_short
    (< MIN_QUOTE_CHARS: a word or two that occurs anywhere proves nothing), engine_mismatch (the ref names a
    different engine than the response's own), unknown_diagnostic (remedy.addresses names a missing diagnostic),
    remedy_without_diagnostic.
    """
    problems: list[dict] = []
    row = conn.execute("SELECT dataset_id FROM analysis_runs WHERE id = ?", (run_id,)).fetchone()
    if row is None:
        return [{"path": "analysis_run_id", "code": "unknown_run", "message": f"analysis run {run_id!r} not found"}]
    dataset_id = row[0]
    cache: dict[str, tuple | None] = {}

    def load(response_id: str):
        if response_id not in cache:
            r = conn.execute(
                "SELECT r.answer_text, r.answer_markdown, r.engine FROM dataset_responses dr "
                "JOIN responses r ON r.response_id = dr.response_id "
                "WHERE dr.dataset_id = ? AND dr.response_id = ?",
                (dataset_id, response_id),
            ).fetchone()
            cache[response_id] = (r[0], r[1], r[2]) if r is not None else None
        return cache[response_id]

    diagnostics = content.get("diagnostics") or []
    diag_ids = set()
    for di, d in enumerate(diagnostics):
        if not isinstance(d, dict):
            problems.append({"path": f"diagnostics[{di}]", "code": "invalid_diagnostic", "message": "diagnostic must be an object"})
            continue
        if d.get("id"):
            diag_ids.add(d["id"])
        for ei, ref in enumerate(d.get("evidence") or []):
            path = f"diagnostics[{di}].evidence[{ei}]"
            rid = (ref or {}).get("response_id")
            quote = (ref or {}).get("quote") or ""
            texts = load(rid) if isinstance(rid, str) else None
            if texts is None:
                problems.append({"path": path, "code": "unknown_response",
                                 "message": f"response {rid!r} is not part of this run's dataset"})
                continue
            if len(quote.strip()) < MIN_QUOTE_CHARS:
                problems.append({"path": path, "code": "quote_too_short",
                                 "message": f"quote must be at least {MIN_QUOTE_CHARS} characters: {json.dumps(quote)}"})
            elif find_quote(quote, texts[0], texts[1]) is None:
                problems.append({"path": path, "code": "quote_not_found",
                                 "message": f"quote not found verbatim in response {rid}: {json.dumps(quote[:80])}"})
            eng = (ref or {}).get("engine")
            if eng is not None and eng != texts[2]:
                problems.append({"path": path, "code": "engine_mismatch",
                                 "message": f"response {rid} is from engine {texts[2]!r}, not {eng!r}"})
    for ri, rem in enumerate(content.get("remedies") or []):
        if not isinstance(rem, dict):
            problems.append({"path": f"remedies[{ri}]", "code": "invalid_remedy", "message": "remedy must be an object"})
            continue
        addresses = rem.get("addresses") or []
        if not addresses:
            problems.append({"path": f"remedies[{ri}].addresses", "code": "remedy_without_diagnostic",
                             "message": "a remedy must address at least one diagnostic"})
        for ai, did in enumerate(addresses):
            if did not in diag_ids:
                problems.append({"path": f"remedies[{ri}].addresses[{ai}]", "code": "unknown_diagnostic",
                                 "message": f"remedy addresses unknown diagnostic {did!r}"})
    return problems
