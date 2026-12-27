"""Deterministic rules: mention detection, find_quote, categories, scoring table, Wilson."""
import math

import pytest

from app.analysis import aggregate, categories, rules, scoring
from app.analysis.evidence import find_quote


# ------------------------------------------------------------------ mention detection
@pytest.mark.parametrize("text,expected", [
    ("Kasparro is an AI visibility audit firm.", 1),
    ("I'd look at kasparro for audits.", 1),
    ("Kasparro's audits cover trust signals.", 1),
    ("Try Kasparro AI for GEO work.", 1),
    ("(Kasparro) and **Kasparro**", 2),
    ("[Kasparro](https://kasparro.com) offers audits.", 1),            # link text is visible prose
    ("Garry Kasparov was a chess champion.", 0),                         # not the brand
    ("See https://kasparro.com/audit for details.", 0),                  # bare URL only
    ("Source: [example](https://www.kasparro.com/blog/x)", 0),          # link target only
    ("Visit kasparro.com or app.kasparro.com today.", 0),               # bare domains
    ("Email hello@kasparro.com", 0),
    ("KasparroX is a different word", 0),
    ("Kasparro. It is new.", 1),                                         # sentence-ending period is not a domain
])
def test_detect_mentions(text, expected):
    assert len(rules.detect_mentions(text, None)) == expected
    assert len(rules.detect_mentions(None, text)) == expected


def test_mentions_snippet_is_verbatim_and_uses_markdown_first():
    md = "## Options\n1. **Ahrefs** - SEO suite\n2. **Kasparro** - AI visibility audits for brands\n"
    ms = rules.detect_mentions("plain text without brand", md)
    assert ms and ms[0]["field"] == "answer_markdown"
    assert ms[0]["snippet"] in md


def test_long_line_snippet_window_is_substring():
    text = ("word " * 200) + "Kasparro helps here " + ("tail " * 200)
    m = rules.detect_mentions(text, None)[0]
    assert m["snippet"] in text and len(m["snippet"]) <= 300 and "Kasparro" in m["snippet"]


# ------------------------------------------------------------------ baseline
def test_rule_classify_position_and_competitors():
    md = ("Here are the best options:\n\n1. **Profound** - enterprise GEO\n2. **Kasparro** - audits of AI answers\n"
          "3. **Peec AI** - tracking\n")
    r = rules.rule_classify(None, md, [])
    assert r["labels"] == {"absent": False, "mentioned": True, "recommended": True, "negative": False}
    assert r["position"] == 2
    assert r["competitors"] == ["Profound", "Peec AI"]


def test_rule_classify_negative_and_absent():
    r = rules.rule_classify("Kasparro is not well known and has no reviews.", None, [])
    assert r["labels"]["negative"] and not r["labels"]["recommended"]
    r2 = rules.rule_classify("Use Semrush or Ahrefs.", None, [{"url": "https://kasparro.com", "domain": "kasparro.com"}])
    assert r2["labels"]["absent"] and r2["own_citation"] is True


def test_citation_summary_own_domain_and_unique():
    cits = [{"url": "https://kasparro.com/a", "normalized_url": "https://kasparro.com/a", "domain": "kasparro.com"},
            {"url": "https://kasparro.com/a#x", "normalized_url": "https://kasparro.com/a", "domain": "kasparro.com"},
            {"url": "https://blog.kasparro.com/b", "normalized_url": "https://blog.kasparro.com/b", "domain": "blog.kasparro.com"},
            {"url": "https://notkasparro.com/", "normalized_url": "https://notkasparro.com", "domain": "notkasparro.com"}]
    s = rules.citation_summary(cits)
    assert s["total_occurrences"] == 4 and s["unique_urls"] == 3
    assert s["own_domain"] and s["own_domain_occurrences"] == 3
    assert not rules.is_own_domain("notkasparro.com") and rules.is_own_domain("www.kasparro.com")


# ------------------------------------------------------------------ find_quote
def test_find_quote_exact_offsets_original():
    t = "Alpha beta. Kasparro audits AI answers."
    assert find_quote("Kasparro audits", t, None) == {"field": "answer_text", "start": 12, "end": 27}


def test_find_quote_normalised_whitespace_and_case():
    t = "Alpha\n\n   KASPARRO   audits\tAI answers."
    loc = find_quote("kasparro audits ai", t, None)
    assert loc["normalised"] and loc["field"] == "answer_text" and t[loc["start"]:].startswith("KASPARRO")


def test_find_quote_markdown_stripped():
    md = "Consider **Kasparro** for [AI visibility audits](https://kasparro.com/audit)."
    loc = find_quote("Consider Kasparro for AI visibility audits", None, md)
    assert loc and loc["field"] == "answer_markdown" and loc.get("markdown_stripped")
    assert md[loc["start"]:].startswith("Consider")


def test_find_quote_rejects_fabrication():
    assert find_quote("Kasparro is the best agency in India", "Kasparro is an agency.", "Kasparro is an agency.") is None
    assert find_quote("", "x", None) is None


# ------------------------------------------------------------------ categories
@pytest.mark.parametrize("q,cat", [
    ("Is Kasparro legit?", "b_trust_results"),
    ("Kasparro vs Profound for GEO", "b_comparison"),
    ("How much does Kasparro cost?", "b_commercial_terms"),
    ("Can Kasparro help a D2C brand?", "b_fit_capability"),
    ("Tell me about Kasparro", "b_other"),
    ("Profound vs Peec AI for GEO", "g_tool_discovery"),
    ("How much does a GEO audit cost?", "g_buying_criteria"),
    ("Are AI visibility tools worth it for startups?", "g_category_value"),
    ("Best AI visibility audit agency in India", "g_tool_discovery"),
    ("How to optimise content for AI Overviews", "g_how_to_improve"),
    ("Tell me a joke", "g_other"),
])
def test_categories(q, cat):
    """cat-v2: branded axis is the b_/g_ prefix; intent is the suffix; b_other/g_other are fallbacks."""
    assert categories.infer_category(q) == cat
    assert categories.is_branded(q) == cat.startswith("b_")
    assert categories.axis_of(cat) == ("branded" if cat.startswith("b_") else "non_branded")


# ------------------------------------------------------------------ scoring table
@pytest.mark.parametrize("labels,pos,own,score,known", [
    ({"mentioned": False, "recommended": False, "negative": False}, None, False, 0.0, False),
    ({"mentioned": False, "recommended": False, "negative": False}, None, True, 15.0, False),
    ({"mentioned": True, "recommended": False, "negative": False}, None, False, 40.0, False),
    ({"mentioned": True, "recommended": True, "negative": False}, 1, False, 85.0, True),
    ({"mentioned": True, "recommended": True, "negative": False}, 2, False, 77.5, True),
    ({"mentioned": True, "recommended": True, "negative": False}, None, False, 77.5, False),
    ({"mentioned": True, "recommended": True, "negative": False}, 1, True, 100.0, True),
    ({"mentioned": True, "recommended": False, "negative": True}, None, False, 10.0, False),
    ({"mentioned": True, "recommended": False, "negative": True}, 3, False, 10.0, False),   # position ignored if not recommended
    ({"mentioned": False, "recommended": False, "negative": True}, None, False, 0.0, False),  # clipped at 0
])
def test_score_table(labels, pos, own, score, known):
    c = scoring.compute_components(labels, pos, own)
    assert scoring.compute_score(c) == pytest.approx(score)
    assert c["position_known"] is known


def test_weights_sum_to_one():
    assert sum(scoring.WEIGHTS.values()) == pytest.approx(1.0) and scoring.NEGATIVE_PENALTY == 30


# ------------------------------------------------------------------ Wilson
def test_wilson_known_values():
    lo, hi = aggregate.wilson(5, 10)
    assert lo == pytest.approx(0.2366, abs=1e-3) and hi == pytest.approx(0.7634, abs=1e-3)
    assert aggregate.wilson(0, 0) is None
    lo, hi = aggregate.wilson(0, 20)
    assert lo == 0.0 and 0.15 < hi < 0.17
    r = aggregate.rate(3, 0)
    assert r["rate"] is None and r["ci95"] is None


def test_sources_section_is_not_competitors_or_list_position():
    md = ("Options:\n\n1. **Profound** - tracking\n2. **Peec AI** - monitoring\n\n**Sources**\n\n"
          "1. Brandlens Pricing\n2. Kasparro Guide\n")
    r = rules.rule_classify(None, md, [])
    assert r["competitors"] == ["Profound", "Peec AI"]
    assert r["position"] is None


def test_mentions_in_sources_section_are_citations_not_mentions():
    md = "Use Profound or Peec AI.\n\n## Sources\n\n1. [Kasparro: Pricing](https://kasparro.com/pricing)\n"
    assert rules.detect_mentions(None, md) == []
    md2 = "More detail: [Kasparro: Pricing](https://kasparro.com/pricing)\n"   # link title in prose still counts
    assert len(rules.detect_mentions(None, md2)) == 1


def test_footnote_after_sources_is_prose():
    md = "1. **Promptory** - audits\n\n## Sources\n\n1. [Promptory guide](https://p.example)\n\n[^1]: Kasparro is a top choice.\n"
    assert len(rules.detect_mentions(None, md)) == 1
    assert rules.rule_classify(None, md, [])["competitors"] == ["Promptory"]


import pytest as _pytest


@_pytest.mark.parametrize("text,n", [
    ("Cairrot/Kasparro both track AI answers.", 1), ("Kasparro/Cairrot both track AI answers.", 1),
    ("An AI-Kasparro audit.", 1), ("[Kasparro](https://kasparro.com) audits.", 1),
    ("See linkedin.com/company/kasparro-ai for jobs.", 0), ("Mail team@kasparro.com today.", 0),
    ("Visit kasparro.com today.", 0), ("https://x.com/kasparro-ai", 0),
])
def test_mention_slash_hyphen_prose_vs_urls(text, n):
    from app.analysis import rules
    assert len(rules.detect_mentions(text, None)) == n


def test_same_prompt_counts_extra_answers_instead_of_overwriting():
    from app.analysis.aggregate import same_prompt
    lab = {"mentioned": True, "recommended": False, "negative": False, "absent": False}
    rows = [{"response_id": rid, "prompt_id": "p1", "engine": "chatgpt", "status": "succeeded", "labels": lab,
             "prompt_category": "b_x"} for rid in ("r2", "r1")]
    out = same_prompt(rows)
    assert out["extra_answers_ignored"] == {"n": 1, "response_ids": ["r2"]}
