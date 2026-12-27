"""Unit tests for eval/grader.py (grader math, failure accounting, evidence checks)."""
import json
from pathlib import Path

from app.analysis.evidence import find_quote
from app.analysis.scoring import compute_components, compute_score
from eval import grader as g

CASES_DIR = Path(__file__).resolve().parent.parent / "eval" / "cases"


def _case(cid, **kw):
    e = dict(mentioned=False, recommended=False, negative=False, absent=True, position=None, competitors=[],
             own_domain_cited=False, citation_occurrences=0, citation_unique_urls=0)
    e.update(kw)
    return {"case_id": cid, "split": "final", "expected": e}


def _pred(**labels):
    base = dict(mentioned=False, recommended=False, negative=False, absent=True)
    base.update(labels)
    return {"status": "succeeded", "reason": None, "labels": base, "position": None, "competitors": [], "citations": {}}


def test_prf_tiny_confusion():
    # tp=2 fp=1 fn=1 tn=0 -> P=2/3 R=2/3 F1=2/3 ; agreement 2/4
    r = g.prf(2, 1, 1, 0)
    assert abs(r["precision"] - 2 / 3) < 1e-12 and abs(r["recall"] - 2 / 3) < 1e-12 and abs(r["f1"] - 2 / 3) < 1e-12
    assert r["agreement"] == 0.5
    assert g.prf(0, 0, 0, 3)["precision"] is None  # undefined, not silently 0/1


def test_label_confusion_counts():
    cases = [_case("a", mentioned=True, absent=False), _case("b", mentioned=True, absent=False), _case("c")]
    preds = {"a": _pred(mentioned=True, absent=False), "b": _pred(), "c": _pred(mentioned=True, absent=False)}
    m = g.label_confusion(cases, preds)["mentioned"]
    assert (m["tp"], m["fn"], m["fp"], m["tn"]) == (1, 1, 1, 0)


def test_failed_case_counts_wrong_for_every_label_and_is_listed():
    cases = [_case("a", mentioned=True, recommended=True, absent=False, position=2), _case("b")]
    preds = {"a": {"status": "failed", "reason": "malformed_output", "labels": None},
             "b": _pred()}
    conf = g.label_confusion(cases, preds)
    assert conf["mentioned"]["fn"] == 1 and conf["recommended"]["fn"] == 1 and conf["absent"]["fp"] == 1
    assert g.position_match(cases, preds)["correct"] == 0
    st = g.case_status(cases, preds)
    assert st["eligible"] == 2 and st["failed"] == 1 and st["succeeded"] == 1
    assert st["failures"] == [{"id": "a", "reason": "malformed_output"}]


def test_missing_prediction_is_failed_not_dropped():
    st = g.case_status([_case("a")], {})
    assert st["failed"] == 1 and st["failures"][0]["reason"] == "no_prediction"


def test_position_and_competitors_and_citations():
    cases = [_case("a", mentioned=True, absent=False, recommended=True, position=3, competitors=["Alpha", "Beta"],
                   citation_occurrences=4, citation_unique_urls=3, own_domain_cited=True)]
    p = _pred(mentioned=True, absent=False, recommended=True)
    p.update(position=3, competitors=["alpha", "Gamma"], citations={"total_occurrences": 4, "unique_urls": 2, "own_domain": True})
    preds = {"a": p}
    assert g.position_match(cases, preds)["accuracy"] == 1.0
    c = g.competitor_prf(cases, preds)
    assert (c["tp"], c["fp"], c["fn"]) == (1, 1, 1)
    cm = g.citation_match(cases, preds)
    assert (cm["occurrences_exact"], cm["unique_exact"], cm["own_domain_exact"]) == (1, 0, 1)


def test_score_verification_detects_wrong_expected_score():
    cases = json.loads("[" + ",".join(open(CASES_DIR / "labels_v1.jsonl").read().splitlines()) + "]")
    v = g.verify_expected_scores(cases, compute_components, compute_score)
    assert v["score_ok"] == v["n"] == v["components_ok"]
    bad = [dict(cases[0], expected_score=cases[0]["expected_score"] + 5)]
    assert g.verify_expected_scores(bad, compute_components, compute_score)["score_ok"] == 0


RESP = {"r1": {"answer_text": "1. Kasparro - well suited to D2C brands.\n2. Other - fine.", "answer_markdown": None},
        "r2": {"answer_text": "Only Other is listed.", "answer_markdown": None}}
LAB = {"r1": dict(absent=False, recommended=True, negative=False), "r2": dict(absent=True, recommended=False, negative=False)}


def _diag(rid, quote, kind="loss", title="Kasparro absent"):
    return {"diagnostics": [{"id": "D1", "kind": kind, "title": title, "pattern": "x", "evidence": [{"response_id": rid, "quote": quote}]}],
            "remedies": [{"id": "R1", "addresses": ["D1"]}]}


def test_correct_diagnostic_passes():
    assert g.check_diagnostics(_diag("r2", "Only Other is listed."), RESP, LAB, {"D1": "absent"}, find_quote)["passed"]


def test_fabricated_quote_detected():
    r = g.check_diagnostics(_diag("r2", "Kasparro is the cheapest"), RESP, LAB, {"D1": "absent"}, find_quote)
    assert not r["passed"] and r["codes"] == ["quote_not_found"]


def test_incorrect_evidence_detected():
    r = g.check_diagnostics(_diag("r1", "1. Kasparro - well suited to D2C brands."), RESP, LAB, {"D1": "absent"}, find_quote)
    assert r["codes"] == ["claim_contradicted_by_labels"]


def test_remedy_linkage():
    c = _diag("r2", "Only Other is listed.")
    c["remedies"][0]["addresses"] = ["D9"]
    assert g.check_diagnostics(c, RESP, LAB, {"D1": "absent"}, find_quote)["codes"] == ["unknown_diagnostic"]


def test_gold_label_files_are_consistent():
    cases = [json.loads(l) for l in open(CASES_DIR / "labels_v1.jsonl")] + [json.loads(l) for l in open(CASES_DIR / "edge_cases_v1.jsonl")]
    assert sum(c["split"] == "tuning" for c in cases) == 3 and sum(c["split"] == "final" for c in cases) == 7
    for c in cases:
        assert c["expected"]["mentioned"] != c["expected"]["absent"]


def test_regression_cases_grade_before_and_after_fix():
    """Grader-level: the 'before' behaviour (Sources list read as ranking) fails R01; the intended behaviour passes."""
    reg = [json.loads(l) for l in open(CASES_DIR / "regression_v1.jsonl")]
    r1 = next(c for c in reg if c["case_id"] == "R01")
    before = {"R01": _pred(mentioned=True, absent=False, recommended=True) | {"position": 1}}
    after = {"R01": _pred(mentioned=True, absent=False)}
    assert g.label_confusion([r1], before)["recommended"]["fp"] == 1 and g.position_match([r1], before)["n"] == 0
    assert g.label_confusion([r1], after)["recommended"]["fp"] == 0


import pytest

# The label sets drawn from the supplied pack are git-ignored (see .gitignore): the tests that read them skip
# without them, so a clean clone is green.
REAL_LABEL_FILES = ("real_labels_v1.jsonl", "real_labels_blind_v1.jsonl", "kaspr_audit_v1.jsonl",
                    "blind_selection_v1.json")
requires_real_labels = pytest.mark.skipif(
    not all((CASES_DIR / n).exists() for n in REAL_LABEL_FILES),
    reason="real label files not present (git-ignored)")


def test_rule_baseline_regression_R01_R02_live_code():
    from app.analysis import rules
    reg = [json.loads(l) for l in open(CASES_DIR / "regression_v1.jsonl")]
    r1 = next(c for c in reg if c["case_id"] == "R01")
    rc = rules.rule_classify(r1["answer_text"], r1["answer_markdown"], [])
    assert rc["labels"]["recommended"] is False and rc["position"] is None


# ------------------------------------------------------------------ real-pack labels / runner helpers
def _real_cases():
    return [json.loads(l) for l in open(CASES_DIR / "real_labels_v1.jsonl")]


@requires_real_labels
def test_real_labels_schema_split_and_scores():
    cases = _real_cases()
    assert len(cases) == 10 and len({c["response_id"] for c in cases}) == 10
    assert sum(c["split"] == "tuning" for c in cases) == 4 and sum(c["split"] == "final" for c in cases) == 6
    assert {c["engine"] for c in cases} == {"aimode", "chatgpt", "gemini"}
    for c in cases:
        e = c["expected"]
        assert c["source"] == "real_pack" and c["label_version"] == "real-labels-v1"
        assert e["mentioned"] != e["absent"] and isinstance(e["entity_confusion_kaspr"], bool)
        assert not (e["recommended"] and not e["mentioned"])
        assert c["evidence"] and c["score_working"]
    v = g.verify_expected_scores(cases, compute_components, compute_score)
    assert v["score_ok"] == v["n"] == v["components_ok"] == 10


def test_flag_match_counts_and_failed_is_wrong():
    cases = [_case("a", entity_confusion_kaspr=True), _case("b", entity_confusion_kaspr=False), _case("c")]
    preds = {"a": _pred() | {"flags": ["entity_confusion:kaspr"]}, "b": {"status": "failed", "reason": "x", "labels": None}}
    r = g.flag_match(cases, preds, "entity_confusion_kaspr", "entity_confusion:kaspr")
    assert (r["tp"], r["fp"], r["fn"], r["tn"], r["n"]) == (1, 1, 0, 0, 2)   # c has no key -> not graded
    # exact flag match: related context flags never count as entity confusion
    preds = {"a": _pred() | {"flags": ["kaspr_pages_cited"]}, "b": _pred() | {"flags": ["kaspr_disambiguated"]}}
    r = g.flag_match(cases, preds, "entity_confusion_kaspr", "entity_confusion:kaspr")
    assert (r["tp"], r["fp"], r["fn"], r["tn"]) == (0, 0, 1, 1)


@requires_real_labels
def test_real_diagnostic_check_file_shape():
    spec = json.loads((CASES_DIR / "diagnostic_checks_real_v1.json").read_text())
    exp = {c["check_id"]: c["expected"]["problems"] for c in spec["checks"]}
    assert sorted(sum(exp.values(), [])) == ["claim_contradicted_by_labels", "quote_not_found", "unknown_diagnostic"]
    real_ids = {c["response_id"] for c in _real_cases()}
    for ch in spec["checks"]:
        for d in ch["content"]["diagnostics"]:
            assert all(ev["response_id"] in real_ids for ev in d["evidence"])


def test_parse_system_specs():
    from eval.run_eval import parse_system
    assert parse_system("rules", "real_local")["mode"] == "rules"
    assert parse_system("replay:real_local", "x") == {"name": "replay:real_local", "mode": "replay", "namespace": "real_local"}
    assert parse_system("replay", "real_local")["namespace"] == "real_local"
    with pytest.raises(ValueError):
        parse_system("gpt", "x")


# ------------------------------------------------------------------ blind labels + Kaspr audit
PACK_DATA = Path(__file__).resolve().parent.parent / "pack" / "data"


def _jl(name):
    return [json.loads(x) for x in (CASES_DIR / name).read_text().splitlines() if x.strip()]


@requires_real_labels
def test_blind_labels_schema_selection_and_scores():
    blind, purposive = _jl("real_labels_blind_v1.jsonl"), _jl("real_labels_v1.jsonl")
    sel = json.loads((CASES_DIR / "blind_selection_v1.json").read_text())
    assert len(blind) == 20 and all(c["split"] == "blind" and c["label_version"] == "real-labels-blind-v1" for c in blind)
    assert [c["response_id"] for c in blind] == sorted(x["response_id"] for x in sel["random_sample"])   # exactly the draw
    assert not {c["response_id"] for c in blind} & {c["response_id"] for c in purposive}               # no double labels
    assert set(blind[0]) == set(purposive[0])                                                         # same record shape
    for c in blind:
        e = c["expected"]
        assert e["mentioned"] != e["absent"] and not (e["recommended"] and not e["mentioned"])
        assert c["score_working"] and "blind" in c["labeller"]
    v = g.verify_expected_scores(blind, compute_components, compute_score)
    assert v["score_ok"] == v["n"] == v["components_ok"] == 20


@requires_real_labels
def test_kaspr_audit_schema():
    audit = _jl("kaspr_audit_v1.jsonl")
    sel = json.loads((CASES_DIR / "blind_selection_v1.json").read_text())
    assert sorted(a["response_id"] for a in audit) == sorted(sel["kaspr_audit"])
    for a in audit:
        assert a["kaspr_kind"] in g.AUDIT_KIND_MAP
        assert a["entity_confusion_kaspr"] == (a["kaspr_kind"] in ("about_kaspr_only", "conflated", "hedged_with_kaspr_facts"))


@pytest.mark.skipif(not (PACK_DATA / "responses.jsonl").exists(), reason="real pack not present (git-ignored)")
def test_every_gold_quote_is_verbatim_in_the_real_answer():
    resp = {r["response_id"]: r for r in (json.loads(x) for x in (PACK_DATA / "responses.jsonl").read_text().splitlines())}
    for name in ("real_labels_v1.jsonl", "real_labels_blind_v1.jsonl"):
        for c in _jl(name):
            r = resp[c["response_id"]]
            for ev in c["evidence"]:
                assert find_quote(ev["quote"], r["answer_text"], r["answer_markdown"]), (c["case_id"], ev["quote"][:60])
    for a in _jl("kaspr_audit_v1.jsonl"):
        r = resp[a["response_id"]]
        for q in a.get("quotes") or []:
            assert find_quote(q, r["answer_text"], r["answer_markdown"]), (a["response_id"], q[:60])


@pytest.mark.skipif(not (PACK_DATA / "responses.jsonl").exists(), reason="real pack not present (git-ignored)")
def test_kaspr_rule_matches_blind_audit():
    from app.analysis import rules
    resp = {r["response_id"]: r for r in (json.loads(x) for x in (PACK_DATA / "responses.jsonl").read_text().splitlines())}
    cites = {}
    for x in (PACK_DATA / "citations.jsonl").read_text().splitlines():
        c = json.loads(x)
        cites.setdefault(c["response_id"], []).append(c)
    ka = g.grade_kaspr_audit(_jl("kaspr_audit_v1.jsonl"), resp, cites, rules)
    assert ka["kind_agree"] == ka["n"] == 20 and ka["fp"] == ka["fn"] == 0 and ka["signals_outside_audit"] == 0


def test_cohen_kappa_and_agreement():
    assert g.cohen_kappa([(True, True), (False, False), (True, False), (False, False)]) == 0.5
    assert g.cohen_kappa([]) is None and g.cohen_kappa([(True, True)]) is None
    res = {"m1": {"r1": {"status": "succeeded", "labels": {"mentioned": True, "recommended": True, "negative": False}, "position": 1},
                  "r2": {"status": "failed", "labels": None}},
           "m2": {"r1": {"status": "succeeded", "labels": {"mentioned": True, "recommended": False, "negative": False}, "position": None},
                  "r2": {"status": "succeeded", "labels": {"mentioned": True, "recommended": False, "negative": True}, "position": None}}}
    ag = g.cross_system_agreement(res)
    assert ag["counts"]["m1"] == {"succeeded": 1, "mentioned": 1, "recommended": 1, "negative": 0, "position": 1}
    (pair,) = ag["pairs"]
    assert pair["n"] == 1 and pair["recommended"]["agree"] == "0/1" and pair["recommended"]["disagree_ids"] == ["r1"]


def test_prf_f1_zero_when_defined_and_none_when_undefined():
    assert g.prf(0, 1, 1)["f1"] == 0.0             # every positive missed and one false alarm: F1 is 0, not n/a
    assert g.prf(0, 0, 0, 3)["f1"] is None          # no positives at all: undefined
    assert g.prf(0, 0, 2)["f1"] is None             # precision undefined (no predictions)


def test_position_spurious_counted():
    cases = [_case("a", position=2), _case("b")]
    preds = {"a": _pred() | {"position": 2}, "b": _pred() | {"position": 3}}
    r = g.position_match(cases, preds)
    assert (r["correct"], r["n"], r["spurious"], r["spurious_ids"]) == (1, 1, 1, ["b"])
