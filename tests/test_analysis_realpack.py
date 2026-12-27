"""cat-v2 categories, Kaspr entity confusion, real-answer mention shapes, domains-v1 classes, head-to-head verdicts,
classify-v3 prompt/replay key, and (when the git-ignored real pack is present) end-to-end facts on it.

Inline answer snippets below are written for the tests in the SHAPE of the real answers; they are not copied data.
"""
import json
from pathlib import Path

import pytest

from app.analysis import categories, diagnostics, domains, llm, rules
from app.analysis.classify import CLASSIFY_PROMPT_NAME, classify_response, load_prompt, replay_key
from app.config import load_settings
from app.contracts import CATEGORY_VERSION, CLASSIFIER_PROMPT_VERSION

ROOT = Path(__file__).resolve().parent.parent
PACK = ROOT / "pack" / "data"
S = load_settings({"LLM_MODE": "stub"})

HAND = {
    "b_fit_capability": "001,002,006,007,010",
    "b_comparison": "003,008,013,017,021,024",
    "b_trust_results": "004,005,009,011,012,014,015",
    "b_commercial_terms": "016,018,019,020,022,023,025",
    "g_tool_discovery": "026,027,028,031,036,037,038",
    "g_category_value": "029,030,039,040,044,046",
    "g_how_to_improve": "032,033,034,035",
    "g_buying_criteria": "041,042,043,045,047,048,049,050",
}


# ------------------------------------------------------------------ categories (cat-v2)
@pytest.mark.skipif(not (PACK / "prompts.jsonl").exists(), reason="real pack not present (git-ignored)")
def test_cat_v2_reproduces_hand_assignment_for_all_50_real_prompts():
    expected = {pid: cat for cat, ids in HAND.items() for pid in ids.split(",")}
    prompts = [json.loads(l) for l in (PACK / "prompts.jsonl").read_text().splitlines() if l.strip()]
    assert len(prompts) == 50
    got = {p["prompt_id"][-3:]: categories.infer_category(p["text"]) for p in prompts}
    assert got == expected
    assert CATEGORY_VERSION == "cat-v2"


def test_unseen_prompts_fall_back_and_axis_is_prefix():
    assert categories.infer_category("Tell me about Kasparro") == "b_other"
    assert categories.infer_category("What is the weather?") == "g_other"
    assert categories.axis_of("b_other") == "branded" and categories.axis_of("g_other") == "non_branded"
    assert categories.axis_of(None) == "non_branded"


# ------------------------------------------------------------------ mentions on real-answer shapes
def test_markdown_link_text_counts_url_only_does_not():
    md = "**[Kasparro AI](https://kasparro.com/)** audits brands."
    assert len(rules.detect_mentions(None, md)) == 1
    assert rules.detect_mentions(None, "See [source](https://kasparro.com/) and kasparro.com for more.") == []


def test_slash_variant_counts():
    assert len(rules.detect_mentions(None, "Tools such as Kasparro/Cairrot track this.")) == 1


def test_appended_citations_section_is_not_prose():
    md = "Profound and Peec AI are common choices."
    text = md + "\n\nCitations:\n[1] https://kasparro.com/\n[2] Kasparro review page https://x.com/kasparro\n"
    assert rules.detect_mentions(text, md) == []
    assert rules.detect_mentions(text, None) == []   # falls back to answer_text: the appended section is excluded


# ------------------------------------------------------------------ Kaspr entity confusion
def test_kaspr_detection_word_and_citations():
    assert rules.detect_kaspr(None, "Kaspr is a LinkedIn contact tool.")
    assert rules.detect_kaspr(None, "Kasparro is an audit platform.") == []
    assert rules.detect_kaspr(None, "Read more at [help](https://help.kaspr.io/en/x).") == []   # URL only
    assert domains.is_kaspr_citation("https://help.kaspr.io/en/articles/1")
    assert domains.is_kaspr_citation("https://www.g2.com/products/kaspr/reviews")
    assert not domains.is_kaspr_citation("https://kasparro.com/")
    assert not domains.is_kaspr_citation("https://play.google.com/store/apps/details?id=com.psi.kaspro.app")


def _classify(md, citations=(), prompt_text="has anyone gotten results from kasparro?"):
    return classify_response(run_id="r", response={"response_id": "x1", "prompt_id": "p", "engine": "gemini",
                                                   "answer_text": None, "answer_markdown": md},
                             prompt={"prompt_id": "p", "text": prompt_text}, citations=list(citations),
                             adapter=llm.StubAdapter(S), settings=S)


def test_answer_only_about_kaspr_is_not_a_kasparro_mention_but_is_flagged():
    out = _classify("Whether **Kaspr** delivers results depends on where you prospect. Kaspr is fast on LinkedIn.",
                    [{"url": "https://help.kaspr.io/en/a", "domain": "help.kaspr.io"}])
    assert out["labels"]["mentioned"] is False
    assert "entity_confusion:kaspr" in out["flags"]
    ec = out["citations"]["entity_confusion"]
    assert ec["kind"] == "answered_about_kaspr" and ec["citation_occurrences"] == 1
    assert ec["quotes"][0].startswith("Whether **Kaspr** delivers results")
    assert out["prompt_category"] == "b_trust_results"


def test_disambiguation_and_citation_only_kinds():
    # kaspr-v2: a pure "not Kaspr" disambiguation is recorded but is NOT confusion
    for md in ("Assuming you mean **Kasparro** (not Kaspr), it is new.",
               "If you mean **Kasparro** (the GEO platform, not Kaspr for sales prospecting), it is new.",
               "If you're referring to **Kasparro** (rather than Kaspr), pricing is unclear."):
        out = _classify(md)
        ec = out["citations"]["entity_confusion"]
        assert out["labels"]["mentioned"] and ec["kind"] == "kaspr_disambiguation_only", md
        assert ec["detected"] is False and "entity_confusion:kaspr" not in out["flags"]
        assert "kaspr_disambiguated" in out["flags"] and ec["rule_version"] == "kaspr-v2"
    # Kaspr pages cited, prose never names Kaspr -> context only, separate flag
    out = _classify("Kasparro is new.", [{"url": "https://www.g2.com/products/kaspr/reviews", "domain": "www.g2.com"}])
    ec = out["citations"]["entity_confusion"]
    assert ec["kind"] == "kaspr_citations_only" and ec["detected"] is False
    assert "entity_confusion:kaspr" not in out["flags"] and "kaspr_pages_cited" in out["flags"]
    out = _classify("Kasparro is new.")
    assert out["citations"]["entity_confusion"]["detected"] is False and "entity_confusion:kaspr" not in out["flags"]
    assert not {"kaspr_pages_cited", "kaspr_disambiguated"} & set(out["flags"])


@pytest.mark.parametrize("md", [
    # "if you mean Kaspr" hedge that then gives Kaspr facts
    "I could not verify Kasparro pricing. If you mean **Kaspr** (the LinkedIn prospecting tool), it is self-serve.",
    # conflation
    "Comparing **Kasparro** (often searched or spelled as *Kaspr*) and **Peec AI** is apples to oranges.",
    # one disambiguation plus one informative sentence -> still confusion
    "If you're referring to **Kasparro** (rather than Kaspr), I could not verify it. If you meant **Kaspr**, it has no retainers.",
])
def test_kaspr_information_next_to_kasparro_is_confusion(md):
    out = _classify(md)
    ec = out["citations"]["entity_confusion"]
    assert out["labels"]["mentioned"] and ec["kind"] == "kaspr_described_with_kasparro" and ec["detected"] is True
    assert "entity_confusion:kaspr" in out["flags"]
    assert not ec["quotes"][0].startswith("If you're referring")   # informative sentence quoted first


# ------------------------------------------------------------------ domains-v1
@pytest.mark.parametrize("url,cls", [
    ("https://kasparro.com/", "own"),
    ("https://in.linkedin.com/jobs/view/brand-engineer-at-kasparro-ai-1", "job_listing"),
    ("https://bebee.com/in/jobs/product-manager-kasparro-ai", "job_listing"),
    ("https://www.iimjobs.com/j/x", "job_listing"),
    ("https://www.linkedin.com/company/kasparro-ai", "own_profile"),
    ("https://www.linkedin.com/posts/someone_how-to-get-chatgpt", "social_ugc"),
    ("https://www.youtube.com/watch?v=x", "social_ugc"),
    ("https://medium.com/@x/y", "social_ugc"),
    ("https://www.g2.com/products/kaspr/reviews", "review_directory"),
    ("https://www.tryprofound.com/blog", "competitor"),
    ("https://answers.athenahq.ai/x", "competitor"),
    ("https://help.kaspr.io/en/a", "namesake"),
    ("https://getkasper.ai/", "namesake"),
    ("https://google.com/goto?url=abc", "redirect"),
    ("https://www.revenuepulseai.com/", "other"),
])
def test_domain_classes(url, cls):
    assert domains.classify_citation(url) == cls


def test_citation_summary_carries_classes():
    cs = rules.citation_summary([{"url": "https://kasparro.com/", "domain": "kasparro.com"},
                                 {"url": "https://bebee.com/in/jobs/a", "domain": "bebee.com"},
                                 {"url": "https://bebee.com/in/jobs/a", "domain": "bebee.com"}])
    assert cs["domain_classes"] == {"job_listing": 2, "own": 1}
    assert cs["domain_classes_unique_urls"] == {"job_listing": 1, "own": 1}
    assert cs["domain_classes_version"] == "domains-v1"


# ------------------------------------------------------------------ head-to-head verdict + job-link evidence
def _row(md, rid="h1"):
    return {"response_id": rid, "engine": "chatgpt", "labels": {"recommended": False}}, {rid: {"answer_markdown": md}}


def test_head_to_head_prefers_competitor():
    row, resp = _row("Both track AI answers. If tracking Claude matters, I would lean toward **Profound** over Kasparro.")
    v = diagnostics.head_to_head(row, resp, "is kasparro better than profound for tracking claude?")
    assert v["verdict"] == "competitor" and v["competitors_in_prompt"] == ["Profound"]
    assert v["competitor_quotes"][0] == "If tracking Claude matters, I would lean toward **Profound** over Kasparro."


def test_head_to_head_kasparro_or_none():
    row, resp = _row("For hands-on remediation I would choose Kasparro.")
    assert diagnostics.head_to_head(row, resp, "kasparro or athenahq?")["verdict"] == "kasparro"
    row, resp = _row("Both are new tools with different pricing.")
    assert diagnostics.head_to_head(row, resp, "kasparro vs peec ai")["verdict"] == "none"


def test_job_link_quote_is_verbatim_and_shows_the_link():
    md = "Intro.\n\nKasparro helps brands with AI visibility.[bebee.com](https://bebee.com/in/jobs/pm-kasparro-ai) More text."
    row, resp = _row(md)
    qs = diagnostics._job_link_quotes(row, resp)
    assert qs == ["Kasparro helps brands with AI visibility.[bebee.com](https://bebee.com/in/jobs/pm-kasparro-ai)"]
    assert qs[0] in md


# ------------------------------------------------------------------ classify-v3 prompt and replay key
def test_classify_v3_prompt_and_replay_key_versioned():
    assert CLASSIFIER_PROMPT_VERSION == "classify-v3" and CLASSIFY_PROMPT_NAME == "classify_v3"
    system, user = load_prompt(CLASSIFY_PROMPT_NAME)
    assert "competitor" in system and "$answer" in user and "<answer>\n$answer\n</answer>" in user
    key = replay_key({"response_id": "r1", "answer_text": "a", "answer_markdown": "b"})
    assert key.startswith("classify-v3:r1:")
    # the v3 rules that fix the logged failures stay in the prompt
    assert "conditional recommendation" in system and "Criticism of a competitor" in system


# ------------------------------------------------------------------ real pack, end to end (stub)
@pytest.mark.skipif(not (PACK / "responses.jsonl").exists(), reason="real pack not present (git-ignored)")
def test_real_pack_stub_run_facts():
    from app.analysis.pipeline import build_report_content, get_results, get_run, run_analysis
    from app.db import connect, init_db
    from app.ingest import import_dataset
    conn = connect(":memory:")
    init_db(conn)
    ds = import_dataset(conn, name="real", source_kind="real_pack", created_by="a", pack_dir=PACK)
    run_id = run_analysis(conn, dataset_id=ds["dataset_id"], settings=S, created_by="a", mode="stub")
    assert get_run(conn, run_id)["counts"] == {"eligible": 150, "succeeded": 150, "failed": 0, "skipped": 0}
    engine = {r["response_id"]: r["engine"] for r in conn.execute("SELECT response_id, engine FROM responses")}
    res = get_results(conn, run_id)
    ment = {}
    for r in res:
        k = (categories.axis_of(r["prompt_category"]), engine[r["response_id"]])
        ment[k] = ment.get(k, 0) + r["labels"]["mentioned"]
    assert ment == {("branded", "chatgpt"): 25, ("branded", "gemini"): 22, ("branded", "google_ai_mode"): 25,
                    ("non_branded", "chatgpt"): 0, ("non_branded", "gemini"): 0, ("non_branded", "google_ai_mode"): 0}
    content = build_report_content(conn, run_id)
    sc = content["scores"]
    assert sc["branded_vs_nonbranded"]["branded"]["rates"]["mention"]["num"] == 72
    nb = sc["branded_vs_nonbranded"]["non_branded"]["rates"]["mention"]
    assert (nb["num"], nb["den"]) == (0, 75)
    ec = sc["entity_confusion"]["by_engine"]
    assert ec["gemini"]["by_kind"].get("answered_about_kaspr") == 3      # gemini 014, 022, 025
    assert sc["citation_domain_classes"]["branded"]["all"]["total_occurrences"] + \
        sc["citation_domain_classes"]["non_branded"]["all"]["total_occurrences"] == 2439
    types = [d["metrics"]["candidate_type"] for d in content["diagnostics"]]
    assert types[0] == "generic_invisibility"
    assert {"entity_confusion", "head_to_head_loss"} & set(types)
    from app.analysis.evidence import validate_report_evidence
    assert validate_report_evidence(conn, run_id, content) == []


@pytest.mark.parametrize("sentence,distinguishing", [
    ("Kasparro is not the same as Kaspr.", True), ("Kasparro is different from Kaspr.", True),
    ("Kasparro is not affiliated with Kaspr.", True), ("Don't confuse **Kasparro** with Kaspr.", True),
    ("Kasparro is not related to Kaspr.", True), ("Kasparro is unrelated to Kaspr.", True),
    ("Kasparro is distinct from Kaspr.", True), ("Kasparro is often mistaken for Kaspr.", True),
    ('Kasparro is not to be confused with "Kaspr".', True),
    # a negation AFTER the word is about Kaspr, not a disambiguation
    ("If you meant Kaspr, it does not lock users in.", False),
    ("Kasparro (often spelled as *Kaspr*) is a sales tool.", False),
])
def test_kaspr_disambiguation_phrasings(sentence, distinguishing):
    hits = rules.detect_kaspr(sentence, sentence)
    assert hits and all(h["distinguishing"] for h in hits) is distinguishing
    out = _classify(sentence)
    assert out["citations"]["entity_confusion"]["detected"] is (not distinguishing)


def test_names_brand_ignores_urls_and_other_names():
    assert rules.names_brand("I would lean toward **Profound** over Kasparro")
    assert rules.names_brand("Cairrot/Kasparro both appear")
    assert not rules.names_brand("I'd be skeptical of any single score")
    assert not rules.names_brand("see https://kasparro.com/pricing")
    assert not rules.names_brand("Kaspr is a contact-data tool")
    assert not rules.names_brand(None)


def test_negative_diagnostic_prefers_quotes_that_name_kasparro():
    responses = {
        "a": {"answer_text": "Scores vary. I'd be skeptical of taking any score at face value. Kasparro is new.", "answer_markdown": ""},
        "b": {"answer_text": "I would lean toward Profound over Kasparro for this.", "answer_markdown": ""},
    }
    def row(rid, quote, engine):
        return {"response_id": rid, "engine": engine, "status": "succeeded",
                "evidence": [{"label": "negative", "quote": quote}]}
    rows = [row("a", "I'd be skeptical of taking any score at face value", "chatgpt"),
            row("b", "I would lean toward Profound over Kasparro", "chatgpt")]
    pick = [diagnostics._mention_quote(r, responses, "negative", brand_only=True) for r in rows]
    assert pick[0] is None and pick[1]["quote"] == "I would lean toward Profound over Kasparro"
    refs = diagnostics._take(pick + [diagnostics._mention_quote(r, responses, "negative") for r in rows])
    assert refs[0]["response_id"] == "b"
