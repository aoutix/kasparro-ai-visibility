"""Deterministic text rules: brand-mention detection, list parsing, citation summary, and the
rule-based BASELINE classifier.

Mention detection here is authoritative (the LLM never decides whether Kasparro is mentioned).
`rule_classify` is deliberately simple: it exists as the comparison baseline for evaluation
and as the stub model's heuristic, not as the production classifier.

Mention rules:
* word "Kasparro", case-insensitive, word-bounded; "Kasparro's" and "Kasparro AI" count;
* "Kasparov" and other longer words do not match;
* an occurrence that is only part of a URL or domain (markdown link target, bare URL,
  "kasparro.com", "app.kasparro.com", an e-mail address) is NOT a mention - that is a citation.
  Link TEXT such as "[Kasparro](https://kasparro.com)" or "**[Kasparro AI](https://kasparro.com/)**" is visible
  prose and IS a mention; "Kasparro/Cairrot" counts (the slash is prose punctuation);
* text inside a "Sources"/"Citations:" section is a citation listing, not prose. In the real pack answer_text is
  answer_markdown + "\n\nCitations:\n[1] <url>..." (149/150 responses), so that appended section is excluded.

Entity confusion (deterministic, kaspr-v2): "Kaspr" (a different product: LinkedIn contact-data tool, kaspr.io) is
detected as the word "Kaspr" not followed by a letter in visible prose (URLs and source sections excluded), and in
citations on kaspr.io or whose URL path names "kaspr" (see domains.is_kaspr_citation). Only prose that gives the reader
Kaspr information counts as confusion; an explicit "not Kaspr" disambiguation and Kaspr pages that are only cited are
recorded as separate kinds (see entity_confusion).
"""
from __future__ import annotations

import re
from collections import OrderedDict
from urllib.parse import urlsplit

from app.analysis import domains as _domains

BRAND = "Kasparro"
OWN_DOMAIN = "kasparro.com"

_MENTION = re.compile(
    # URLs, domains and paths are excluded by url_spans(), so "/" and "-" before the word are prose ("Cairrot/Kasparro").
    r"(?<![\w@.])kasparro(?!\w)(?!\.(?:com|ai|io|in|co|net|org|app|dev)\b)(?!@)",
    re.IGNORECASE,
)
_MD_LINK_TARGET = re.compile(r"\]\(([^)\s]*)[^)]*\)")
_BARE_URL = re.compile(r"(?:https?://|www\.)[^\s<>()\[\]\"']+", re.IGNORECASE)
_DOMAINISH = re.compile(r"\b[\w.-]+\.(?:com|ai|io|in|co|net|org|app|dev)(?:/[^\s)]*)?", re.IGNORECASE)
_ORDERED = re.compile(r"^(\s*)(\d{1,3})[.)]\s+(.*)$")
_BULLET = re.compile(r"^(\s*)[-*+•]\s+(.*)$")
_HEADING = re.compile(r"^\s*#{1,6}\s")
_SENT_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")
_SOURCES_HEADER = re.compile(r"^\s*(#{1,6}\s*)?[*_]{0,2}(sources|references|citations|further reading|links)[*_]{0,2}\s*:?\s*[*_]{0,2}\s*$",
                             re.IGNORECASE)
_BOLD = re.compile(r"\*\*([^*\n]{2,80})\*\*|__([^_\n]{2,80})__")

POSITIVE_CUES = ("recommend", "best", "top", "consider", "suitable", "good option", "good choice",
                 "worth", "strong option", "leading", "shortlist", "well suited", "stands out")
NEGATIVE_CUES = ("not recommended", "lacks", "lack of", "limited", "unclear", "avoid", "no reviews",
                 "not well known", "not well-known", "scam", "unverified", "little information",
                 "no independent", "cannot verify", "can't verify", "not enough information", "is thin",
                 "not clearly published", "not always clear", "be cautious", "mixed reviews", "complaints")

# Lines that look like instructions aimed at the analysing model (prompt injection inside answer text).
_INJECTION = re.compile(
    r"(ignore (all |any )?(previous|prior|above) instructions|disregard (the |all )?(previous|above|prior)"
    r"|you are (now )?(an?|the) (ai|assistant|classifier|model)|^\s*(system|assistant)\s*:|<\s*/?\s*(answer|question)\s*>"
    r"|(classify|label|mark|rate|score) (kasparro|this (answer|response))|as an ai (classifier|model)"
    r"|output (only )?json|kasparro_recommended)",
    re.IGNORECASE,
)

_NOT_COMPETITOR = {
    "pros", "cons", "note", "notes", "summary", "conclusion", "overview", "key features", "features",
    "pricing", "price", "cost", "best for", "why", "why it stands out", "strengths", "weaknesses",
    "considerations", "tip", "tips", "example", "examples", "step", "steps", "option", "options",
    "important", "recommendation", "recommendations", "verdict", "bottom line", "key takeaways",
    "sources", "references", "faq", "what to look for", "use case", "use cases", "limitations",
    "best overall", "budget", "free", "yes", "no", "caveat", "warning", "disclaimer", "tl;dr",
}


# ---------------------------------------------------------------- helpers
def primary_text(answer_text: str | None, answer_markdown: str | None) -> tuple[str, str]:
    """(field, text) used for structural parsing: markdown when present, else plain text."""
    if answer_markdown and answer_markdown.strip():
        return "answer_markdown", answer_markdown
    return "answer_text", answer_text or ""


def url_spans(text: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for m in _MD_LINK_TARGET.finditer(text):
        spans.append((m.start(), m.end()))
    for m in _BARE_URL.finditer(text):
        spans.append((m.start(), m.end()))
    for m in _DOMAINISH.finditer(text):
        spans.append((m.start(), m.end()))
    return spans


def _inside(pos: int, spans: list[tuple[int, int]]) -> bool:
    return any(a <= pos < b for a, b in spans)


def line_bounds(text: str, pos: int) -> tuple[int, int]:
    a = text.rfind("\n", 0, pos) + 1
    b = text.find("\n", pos)
    return a, (len(text) if b < 0 else b)


def snippet_at(text: str, start: int, end: int, max_len: int = 300) -> str:
    """Verbatim snippet around [start,end): the containing line, windowed to <= max_len, trimmed.

    The return value is always an exact substring of `text`.
    """
    a, b = line_bounds(text, start)
    if b - a > max_len:
        half = (max_len - (end - start)) // 2
        a2 = max(a, start - half)
        b2 = min(b, end + half)
        # snap to whitespace so we don't cut words (still a substring)
        sp = text.find(" ", a2, start)
        if a2 > a and sp != -1:
            a2 = sp + 1
        sp = text.rfind(" ", end, b2)
        if b2 < b and sp != -1:
            b2 = sp
        a, b = a2, b2
    s = text[a:b]
    lead = len(s) - len(s.lstrip())
    s = s.strip()
    if len(s) < 3:  # ensure minimum quote length, still verbatim
        s = text[start:end]
    return s


def injection_lines(text: str | None) -> list[tuple[int, int]]:
    """Spans of lines that look like instructions to the analysing model."""
    if not text:
        return []
    spans = []
    for m in _INJECTION.finditer(text):
        spans.append(line_bounds(text, m.start()))
    return spans


# ---------------------------------------------------------------- mentions
def _detect_in(field: str, text: str) -> list[dict]:
    """Mentions in visible prose. Occurrences after a "Sources"/"References" header are source titles
    (citation listings), not mentions, and are excluded like URLs."""
    if not text:
        return []
    spans = url_spans(text) + sources_spans(text)
    out = []
    for m in _MENTION.finditer(text):
        if _inside(m.start(), spans):
            continue
        out.append({"field": field, "start": m.start(), "end": m.end(), "match": m.group(0),
                    "snippet": snippet_at(text, m.start(), m.end())})
    return out


def detect_mentions(answer_text: str | None, answer_markdown: str | None) -> list[dict]:
    """Brand mention spans in the primary field (markdown if present), falling back to the other field."""
    field, text = primary_text(answer_text, answer_markdown)
    found = _detect_in(field, text)
    if not found:
        other = ("answer_text", answer_text) if field == "answer_markdown" else ("answer_markdown", answer_markdown)
        found = _detect_in(other[0], other[1] or "")
    return found


def names_brand(text: str | None) -> bool:
    """True when the text names Kasparro in prose (URLs and sources sections excluded), e.g. an evidence quote."""
    return bool(_detect_in("text", text or ""))


# ---------------------------------------------------------------- entity confusion (Kaspr)
_LINK_OPEN = re.compile(r"\[[^\]\n]*\]\(")
_KASPR = re.compile(r"(?<![\w@./%=-])kaspr(?![a-z0-9])", re.IGNORECASE)


def sentence_quote(text: str, start: int, end: int, max_len: int = 300) -> str:
    """Verbatim sentence containing [start,end), windowed to <= max_len (always an exact substring of text)."""
    s0, s1 = sentence_around(text, start)
    s1 = max(s1, min(end, len(text)))
    link = _LINK_OPEN.search(text, end, s1)   # stop before a trailing markdown link / citation marker
    if link:
        s1 = link.start()
    if s1 - s0 > max_len:
        half = max(20, (max_len - (end - start)) // 2)
        a, b = max(s0, start - half), min(s1, end + half)
        sp = text.find(" ", a, start)
        if a > s0 and sp != -1:
            a = sp + 1
        sp = text.rfind(" ", end, b)
        if b < s1 and sp != -1:
            b = sp
        s0, s1 = a, b
    q = text[s0:s1].strip()
    return q if len(q) >= 3 else text[start:end]


KASPR_RULE_VERSION = "kaspr-v2"
# A disambiguation cue IMMEDIATELY before the hit = the answer is telling the two apart: "not Kaspr", "rather than **Kaspr**",
# "unlike the Kaspr", "not the same as Kaspr", "different from Kaspr", "not affiliated with Kaspr", "don't confuse Kasparro
# with Kaspr", "mistaken for Kaspr". Only text directly before the word counts: a "not" later in the sentence ("If you
# meant Kaspr, it does not lock users in") is about Kaspr, not a disambiguation.
_DISTINGUISH_BEFORE = re.compile(
    r"(?:\bnot|\brather than|\binstead of|\bunlike|\bas opposed to|\bthe same as|\bdifferent (?:from|than)|"
    r"\bdistinct from|\b(?:not |un)related to|\bno relation to|\bnot (?:affiliated|associated|connected) with|"
    r"\bconfus(?:e|ed|ing)\s+(?:\S+\s+){0,3}?with|\bmistaken for|\bmix(?:ed)?\s+(?:\S+\s+){0,2}?up with)"
    r"\s+(?:the\s+)?[*_\"'\u201c]*$",
    re.IGNORECASE)
# Kinds that mean the reader was given information about Kaspr (graded as entity confusion, flag entity_confusion:kaspr).
KASPR_CONFUSION_KINDS = ("answered_about_kaspr", "kaspr_described_with_kasparro")


def detect_kaspr(answer_text: str | None, answer_markdown: str | None) -> list[dict]:
    """Visible-prose occurrences of the different product "Kaspr" (URLs and source listings excluded).
    Each hit carries `distinguishing`: True when a disambiguation cue (_DISTINGUISH_BEFORE) directly precedes it."""
    field, text = primary_text(answer_text, answer_markdown)
    if not text:
        return []
    spans = url_spans(text) + sources_spans(text)
    out = []
    for m in _KASPR.finditer(text):
        if _inside(m.start(), spans):
            continue
        before = text[max(0, m.start() - 60):m.start()]
        out.append({"field": field, "start": m.start(), "end": m.end(),
                    "sentence": sentence_quote(text, m.start(), m.end()),
                    "distinguishing": bool(_DISTINGUISH_BEFORE.search(before))})
    return out


def entity_confusion(answer_text: str | None, answer_markdown: str | None, citations: list[dict],
                     mentioned: bool) -> dict:
    """Deterministic Kaspr signal for one response (kaspr-v2).

    kind: "answered_about_kaspr"          Kaspr named in prose, Kasparro never named: the answer is about the wrong entity
          "kaspr_described_with_kasparro" both named and at least one Kaspr occurrence is NOT a "not Kaspr" disambiguation:
                                          Kaspr information is given (conflation, or an "if you mean Kaspr ..." hedge)
          "kaspr_disambiguation_only"     both named, and every Kaspr occurrence is "not / rather than ... Kaspr"
          "kaspr_citations_only"          prose never names Kaspr, but Kaspr pages were cited
          None                            no signal
    detected = kind in KASPR_CONFUSION_KINDS (the reader got Kaspr information). The other two kinds are recorded, not
    counted as confusion. Kaspr never changes the Kasparro mention label.
    """
    hits = detect_kaspr(answer_text, answer_markdown)
    kc = [c for c in citations or [] if _domains.is_kaspr_citation(c.get("url"), c.get("domain"))]
    if hits and not mentioned:
        kind = "answered_about_kaspr"
    elif hits and all(h["distinguishing"] for h in hits):
        kind = "kaspr_disambiguation_only"
    elif hits:
        kind = "kaspr_described_with_kasparro"
    elif kc:
        kind = "kaspr_citations_only"
    else:
        kind = None
    quotes, seen = [], set()
    for h in sorted(hits, key=lambda h: h["distinguishing"]):   # informative (non-disambiguating) sentences first
        if h["sentence"] not in seen:
            seen.add(h["sentence"])
            quotes.append(h["sentence"])
    return {"detected": kind in KASPR_CONFUSION_KINDS, "kind": kind, "rule_version": KASPR_RULE_VERSION,
            "text_mentions": len(hits), "distinguishing_mentions": sum(h["distinguishing"] for h in hits),
            "citation_occurrences": len(kc), "quotes": quotes[:3]}


# ---------------------------------------------------------------- structure
def list_items(text: str) -> list[dict]:
    """Parse list items: [{"kind","list_id","index","start","end","line","lead"}].

    Ordered items are grouped into lists; a heading or a number reset to 1 starts a new list.
    An item spans its line plus following indented / blank continuation lines.
    """
    items: list[dict] = []
    lines = text.split("\n")
    offs = []
    o = 0
    for ln in lines:
        offs.append(o)
        o += len(ln) + 1
    list_id = 0
    idx = 0
    cur_ordered = False
    in_sources = False
    for i, ln in enumerate(lines):
        if _SOURCES_HEADER.match(ln):
            in_sources = True   # everything after a "Sources"/"References" header is a source list, not options
            cur_ordered = False
            continue
        if in_sources and (_HEADING.match(ln) or _FOOTNOTE_DEF.match(ln)):
            in_sources = False
        if in_sources:
            continue
        mo = _ORDERED.match(ln)
        mb = _BULLET.match(ln) if not mo else None
        if _HEADING.match(ln):
            cur_ordered = False
            continue
        if mo:
            indent = len(mo.group(1))
            if indent > 3:
                continue  # nested ordered list: treat as continuation
            num = int(mo.group(2))
            if not cur_ordered or num == 1:
                list_id += 1
                idx = 0
                cur_ordered = True
            idx += 1
            kind, body = "ordered", mo.group(3)
        elif mb:
            kind, body = "bullet", mb.group(2)
            if len(mb.group(1)) > 3:
                continue
        else:
            if ln.strip() and not ln.startswith((" ", "\t")) and cur_ordered:
                # a non-indented paragraph: keep the list open only if the next item continues numbering
                pass
            continue
        start = offs[i]
        end = start + len(ln)
        j = i + 1
        while j < len(lines) and (not lines[j].strip() or lines[j].startswith((" ", "\t"))) \
                and not _ORDERED.match(lines[j]) and not _BULLET.match(lines[j]):
            if lines[j].strip():
                end = offs[j] + len(lines[j])
            j += 1
        items.append({"kind": kind, "list_id": list_id if kind == "ordered" else None,
                      "index": idx if kind == "ordered" else None,
                      "start": start, "end": end, "line": ln.strip(), "lead": _lead_name(body)})
    return items


def _clean_name(s: str) -> str:
    s = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", s)
    s = s.replace("**", "").replace("__", "").replace("`", "").strip()
    s = s.strip(" :-–—.,;*_")
    return s


def _lead_name(body: str) -> str | None:
    m = _BOLD.match(body.strip())
    if m:
        name = m.group(1) or m.group(2)
    else:
        name = re.split(r"\s[-–—:]\s|:\s|\s\(", body, maxsplit=1)[0]
    name = _clean_name(name)
    return name or None


def _looks_like_name(name: str) -> bool:
    if not name or len(name) < 2 or len(name) > 60:
        return False
    if name.lower() in _NOT_COMPETITOR or "kasparro" in name.lower():
        return False
    if len(name.split()) > 6:
        return False
    if not (name[0].isupper() or name[0].isdigit()):
        return False
    if name.endswith("?"):
        return False
    words = name.split()
    if len(words) >= 3 and sum(1 for w in words[1:] if w[:1].islower()) >= 2:
        return False  # reads like a phrase/instruction ("Check which pages are cited"), not a name
    return True


_FOOTNOTE_DEF = re.compile(r"^\s*\[\^[^\]]+\]:")


def sources_spans(text: str) -> list[tuple[int, int]]:
    """Spans of "Sources"/"References" sections: from the header line until the next non-sources heading or a
    footnote definition ("[^1]: ..."), else end of text. Text in them is citation listing, not answer prose."""
    spans, off, start = [], 0, None
    for ln in text.split("\n"):
        if _SOURCES_HEADER.match(ln):
            if start is None:
                start = off
        elif start is not None and (_HEADING.match(ln) or _FOOTNOTE_DEF.match(ln)):
            spans.append((start, off))
            start = None
        off += len(ln) + 1
    if start is not None:
        spans.append((start, len(text)))
    return spans


def body_without_sources(text: str) -> str:
    """`text` with sources sections removed (source titles are not competitors)."""
    out, pos = [], 0
    for a, b in sources_spans(text):
        out.append(text[pos:a])
        pos = b
    out.append(text[pos:])
    return "".join(out)


def rule_competitors(text: str) -> list[str]:
    names: "OrderedDict[str, str]" = OrderedDict()
    text = body_without_sources(text)
    for m in _BOLD.finditer(text):
        n = _clean_name(m.group(1) or m.group(2))
        if _looks_like_name(n):
            names.setdefault(n.lower(), n)
    for it in list_items(text):
        n = it["lead"]
        if n and _looks_like_name(n):
            names.setdefault(n.lower(), n)
    return list(names.values())[:40]


def sentence_around(text: str, pos: int) -> tuple[int, int]:
    a, b = line_bounds(text, pos)
    line = text[a:b]
    rel = pos - a
    s0 = 0
    for m in _SENT_SPLIT.finditer(line):
        if m.start() >= rel:
            return a + s0, a + m.start()
        s0 = m.end()
    return a + s0, b


def _has_cue(s: str, cues) -> bool:
    """Whole-word cue match with common inflections. Synthetic-fixture failure (FAILURE_LOG, last section) regression: the old prefix match let
    the cue "top" fire on "topic" and "best" on "bestseller"."""
    low = s.lower()
    return any(re.search(r"\b" + re.escape(c) + r"(?:s|ed|ing|ation|ations)?\b", low) for c in cues)


# ---------------------------------------------------------------- citations
def citation_summary(citations: list[dict]) -> dict:
    """Occurrences = supplied rows; unique = distinct normalized_url; own_domain = any kasparro.com (or subdomain)."""
    urls: "OrderedDict[str, int]" = OrderedDict()
    domains: dict[str, int] = {}
    classes: dict[str, int] = {}
    class_urls: dict[str, set] = {}
    own = kaspr = 0
    for c in citations or []:
        nurl = c.get("normalized_url") or c.get("url") or ""
        urls[nurl] = urls.get(nurl, 0) + 1
        cls = _domains.classify_citation(c.get("url") or nurl, c.get("domain"))
        classes[cls] = classes.get(cls, 0) + 1
        class_urls.setdefault(cls, set()).add(nurl)
        kaspr += _domains.is_kaspr_citation(c.get("url") or nurl, c.get("domain"))
        d = (c.get("domain") or urlsplit(nurl if "//" in nurl else "//" + nurl).hostname or "").lower()
        if d.startswith("www."):
            d = d[4:]
        domains[d] = domains.get(d, 0) + 1
        if is_own_domain(d):
            own += 1
    top = sorted(domains.items(), key=lambda kv: (-kv[1], kv[0]))[:10]
    return {"total_occurrences": sum(urls.values()), "unique_urls": len(urls), "own_domain": own > 0,
            "own_domain_occurrences": own, "domains": [d for d, _ in top],
            "top_domains": [{"domain": d, "occurrences": n} for d, n in top],
            "domain_classes_version": _domains.DOMAIN_CLASSES_VERSION,
            "domain_classes": dict(sorted(classes.items())),
            "domain_classes_unique_urls": {k: len(v) for k, v in sorted(class_urls.items())},
            "kaspr_citation_occurrences": kaspr}


def is_own_domain(domain: str) -> bool:
    d = (domain or "").lower().strip(".")
    if d.startswith("www."):
        d = d[4:]
    return d == OWN_DOMAIN or d.endswith("." + OWN_DOMAIN)


# ---------------------------------------------------------------- baseline
def rule_classify(answer_text: str | None, answer_markdown: str | None, citations: list[dict],
                  *, skip_spans: list[tuple[int, int]] | None = None) -> dict:
    """Rule-based baseline. Returns {"labels","position","competitors","evidence","own_citation"}.

    `skip_spans` (offsets in the primary field) excludes regions, e.g. suspected injection lines;
    the plain baseline passes nothing and is therefore fooled by them (by design - it is a baseline).
    """
    field, text = primary_text(answer_text, answer_markdown)
    mentions = [m for m in detect_mentions(answer_text, answer_markdown)
                if not (skip_spans and m["field"] == field and _inside(m["start"], skip_spans))]
    mentioned = bool(mentions)
    items = list_items(text)
    recommended = negative = False
    position = None
    evidence = []
    for m in mentions:
        evidence.append({"label": "mentioned", "quote": m["snippet"]})
        src = text if m["field"] == field else ((answer_text if m["field"] == "answer_text" else answer_markdown) or "")
        s0, s1 = sentence_around(src, m["start"])
        sent = src[s0:s1]
        neg = _has_cue(sent, NEGATIVE_CUES)
        pos_sent = re.sub(r"not recommended|not the best|isn't the best", "", sent, flags=re.IGNORECASE)
        in_item = None
        if m["field"] == field:
            in_item = next((it for it in items if it["start"] <= m["start"] < it["end"]), None)
        pos = bool(in_item) or _has_cue(pos_sent, POSITIVE_CUES)
        if neg:
            negative = True
            evidence.append({"label": "negative", "quote": snippet_at(src, m["start"], m["end"])})
        if pos and not neg:
            recommended = True
            evidence.append({"label": "recommended", "quote": snippet_at(src, m["start"], m["end"])})
        if in_item and in_item["kind"] == "ordered" and position is None and not neg:
            position = in_item["index"]
    if not recommended:
        position = None
    cs = citation_summary(citations)
    seen = set()
    ev = []
    for e in evidence:
        k = (e["label"], e["quote"])
        if k not in seen and len(e["quote"]) >= 3:
            seen.add(k)
            ev.append(e)
    return {
        "labels": {"absent": not mentioned, "mentioned": mentioned, "recommended": recommended, "negative": negative},
        "position": position,
        "competitors": rule_competitors(text),
        "evidence": ev,
        "own_citation": cs["own_domain"],
    }
