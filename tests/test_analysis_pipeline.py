"""Pipeline: every response accounted for exactly once, statuses, report content validity, evidence validation."""
import copy
import json
import sqlite3
from pathlib import Path

import pytest

from app.analysis import llm
from app.analysis.evidence import validate_report_evidence
from app.analysis.pipeline import SYNTHETIC_WARNING, build_report_content, get_results, get_run, run_analysis
from app.config import load_settings
from app.contracts import CLASSIFIER_PROMPT_VERSION, ReportContent

SCHEMA = Path(__file__).resolve().parent.parent / "app" / "schema.sql"
S = load_settings({"LLM_MODE": "stub"})

PROMPTS = {
    "p1": "Best AI visibility audit agency in India?",
    "p2": "Which GEO tools are best for ecommerce brands?",
    "p3": "Is Kasparro legit?",
    "p4": "Profound vs Peec AI: which is better?",
}
LIST_WITH = "Top picks:\n\n1. **Profound** - enterprise GEO\n2. **Kasparro** - AI visibility audits\n3. **Peec AI** - tracking\n"
LIST_WITHOUT = "Top picks:\n\n1. **Profound** - enterprise GEO\n2. **Peec AI** - tracking\n3. **Otterly** - monitoring\n"
NEG = "Kasparro is a newer firm with no reviews, so its claims are unverified.\n"
ANSWERS = {
    ("p1", "chatgpt"): LIST_WITH, ("p1", "gemini"): LIST_WITHOUT, ("p1", "google_ai_mode"): LIST_WITHOUT,
    ("p2", "chatgpt"): LIST_WITH, ("p2", "gemini"): LIST_WITHOUT, ("p2", "google_ai_mode"): "",
    ("p3", "chatgpt"): NEG, ("p3", "gemini"): "Kasparro offers audits of AI answers.", ("p3", "google_ai_mode"): NEG,
    ("p4", "chatgpt"): LIST_WITHOUT, ("p4", "gemini"): LIST_WITH, ("p4", "google_ai_mode"): LIST_WITHOUT,
}


def make_db(synthetic=True):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA.read_text())
    conn.execute("INSERT INTO datasets VALUES ('ds1','t','synthetic','inline','analyst','2026-01-01','{}','[]',NULL)")
    conn.execute("INSERT INTO datasets VALUES ('ds2','other','inline','inline','analyst','2026-01-01','{}','[]',NULL)")
    for pid, t in PROMPTS.items():
        conn.execute("INSERT INTO prompts VALUES (?,?,?,?,?)", (pid, t, "h", "{}", "ds1"))
        conn.execute("INSERT INTO dataset_prompts VALUES ('ds1',?,'new')", (pid,))
    for (pid, eng), ans in ANSWERS.items():
        rid = f"{pid}_{eng}"
        raw = json.dumps({"synthetic": synthetic})
        conn.execute("INSERT INTO responses VALUES (?,?,?,?,?,?,?,?,?,?)", (rid, pid, eng, ans, ans, None, None, "h", raw, "ds1"))
        conn.execute("INSERT INTO dataset_responses VALUES ('ds1',?,'new')", (rid,))
    # a response in a different dataset (for cross-dataset evidence check)
    conn.execute("INSERT INTO responses VALUES ('other_r','p1','chatgpt',?,?,NULL,NULL,'h','{}','ds2')", (LIST_WITH, LIST_WITH))
    conn.execute("INSERT INTO dataset_responses VALUES ('ds2','other_r','new')")
    cits = [("c1", "p1_chatgpt", "https://kasparro.com/audit", "kasparro.com"),
            ("c2", "p1_chatgpt", "https://profound.com/", "profound.com"),
            ("c3", "p1_gemini", "https://profound.com/", "profound.com")]
    for key, rid, url, dom in cits:
        conn.execute("INSERT INTO citations VALUES (?,?,?,?,?,NULL,1,'inline',NULL,'h','{}','ds1')", (key, rid, url, url, dom))
        conn.execute("INSERT INTO dataset_citations VALUES ('ds1',?,'new')", (key,))
    conn.commit()
    return conn


def test_every_response_accounted_once_and_failures_visible():
    conn = make_db()
    adapter = llm.StubAdapter(S, faults={"p3_google_ai_mode": "timeout", "p4_gemini": "malformed"})
    run_id = run_analysis(conn, dataset_id="ds1", settings=S, created_by="analyst", adapter=adapter)
    rows = get_results(conn, run_id)
    assert sorted(r["response_id"] for r in rows) == sorted(f"{p}_{e}" for p, e in ANSWERS)
    by = {r["response_id"]: r for r in rows}
    assert by["p2_google_ai_mode"]["status"] == "skipped" and by["p2_google_ai_mode"]["reason"] == "empty_answer"
    assert by["p3_google_ai_mode"]["reason"] == "llm_timeout" and by["p3_google_ai_mode"]["score"] is None
    assert by["p4_gemini"]["reason"] == "malformed_output"
    run = get_run(conn, run_id)
    assert run["status"] == "completed_with_errors"
    assert run["counts"] == {"eligible": 12, "succeeded": 9, "failed": 2, "skipped": 1}
    assert run["execution_mode"] == "stub" and run["usage"]["llm_skipped_no_mention"] >= 4
    assert "ANTHROPIC" not in json.dumps(run["config"]).upper() or "sk-" not in json.dumps(run["config"])

    content = build_report_content(conn, run_id)
    ReportContent.model_validate(content)
    assert content["coverage"]["failed"] == 2 and len(content["coverage"]["failures"]) == 2
    assert SYNTHETIC_WARNING in content["warnings"]
    assert any(w.startswith("Model-quality results unverified: execution mode stub") for w in content["warnings"])
    ov = content["scores"]["overall"]
    assert ov["n_eligible"] == 12 and ov["n_succeeded"] == 9 and ov["rates"]["mention"]["den"] == 9
    assert content["scores"]["by_engine"]["google_ai_mode"]["n_failed"] == 1
    # diagnostics + remedies are evidence-valid
    assert 1 <= len(content["diagnostics"]) <= 3 and len(content["remedies"]) == len(content["diagnostics"])
    assert validate_report_evidence(conn, run_id, content) == []
    assert content["execution"]["synthesis_method"] == "template_synthesis"
    assert content["scores"]["citations"]["own_domain_occurrences"] == 1
    assert content["scores"]["citations"]["urls_reused_across_responses"] == 1


def test_one_internal_error_does_not_abort_run():
    conn = make_db()

    class Boom(llm.StubAdapter):
        def _complete(self, *, task, key, system, user):
            if "p1_chatgpt" in key:
                raise RuntimeError("kaboom")
            return super()._complete(task=task, key=key, system=system, user=user)

    run_id = run_analysis(conn, dataset_id="ds1", settings=S, created_by="a", adapter=Boom(S))
    by = {r["response_id"]: r for r in get_results(conn, run_id)}
    assert by["p1_chatgpt"]["status"] == "failed" and by["p1_chatgpt"]["reason"] == "internal_error:RuntimeError"
    assert len(by) == 12 and get_run(conn, run_id)["status"] == "completed_with_errors"


def test_all_failed_run_is_failed():
    conn = make_db()
    conn.execute("UPDATE responses SET answer_text='Kasparro.', answer_markdown='Kasparro.'")
    run_id = run_analysis(conn, dataset_id="ds1", settings=S, created_by="a",
                          adapter=llm.StubAdapter(S, faults={CLASSIFIER_PROMPT_VERSION: "timeout"}))
    assert get_run(conn, run_id)["status"] == "failed"


def test_evidence_validation_catches_fabrication_and_bad_refs():
    conn = make_db()
    run_id = run_analysis(conn, dataset_id="ds1", settings=S, created_by="a", adapter=llm.StubAdapter(S))
    content = build_report_content(conn, run_id)
    bad = copy.deepcopy(content)
    bad["diagnostics"][0]["evidence"][0]["quote"] = "Kasparro is the undisputed #1 agency in India"
    bad["diagnostics"][0]["evidence"].append({"response_id": "other_r", "quote": "Top picks:", "engine": "chatgpt"})
    bad["diagnostics"][0]["evidence"].append({"response_id": "nope", "quote": "abc", "engine": None})
    bad["remedies"][0]["addresses"] = ["D9"]
    bad["remedies"][1]["addresses"] = []
    codes = sorted(p["code"] for p in validate_report_evidence(conn, run_id, bad))
    assert codes == ["quote_not_found", "remedy_without_diagnostic", "unknown_diagnostic", "unknown_response", "unknown_response"]
    # normalised (whitespace / case) quotes are accepted
    ok = copy.deepcopy(content)
    ok["diagnostics"][0]["evidence"][0]["quote"] = "  " + ok["diagnostics"][0]["evidence"][0]["quote"].upper() + " "
    assert validate_report_evidence(conn, run_id, ok) == []


def test_replay_mode_end_to_end(tmp_path):
    conn = make_db()
    s = load_settings({"LLM_MODE": "replay", "REPLAY_DIR": str(tmp_path)})
    rec = llm.RecordingAdapter(llm.StubAdapter(s), tmp_path / "unit")
    run_analysis(conn, dataset_id="ds1", settings=s, created_by="a", adapter=rec)
    rp = llm.make_adapter(s, namespace="unit")
    run_id = run_analysis(conn, dataset_id="ds1", settings=s, created_by="a", adapter=rp)
    run = get_run(conn, run_id)
    assert run["execution_mode"] == "replay" and run["status"] == "completed"
    content = build_report_content(conn, run_id)
    assert any("recorded" in w and "stub" in w for w in content["warnings"])
    assert all(r["trace"]["execution_mode"] == "replay" for r in get_results(conn, run_id))
    # the run summary names what was replayed, since no model was called
    assert run["replay"]["namespace"] == "unit"
    assert run["replay"]["recorded_from"] and all(x.startswith("stub:") for x in run["replay"]["recorded_from"])


def test_live_synthesis_falls_back_to_templates_on_bad_output():
    """A 'live' adapter whose synthesis output promises rankings is rejected; templates used, evidence kept."""
    conn = make_db()

    class FakeLive(llm.StubAdapter):
        mode, provider, model = "live", "fake", "fake-1"

        def _complete(self, *, task, key, system, user):
            if task == "synthesize":
                return llm.LLMResult(text=json.dumps({"diagnostics": [], "remedies": []}), mode="live", provider="fake", model="m")
            r = super()._complete(task=task, key=key, system=system, user=user)
            r.mode = "live"
            return r

    run_id = run_analysis(conn, dataset_id="ds1", settings=S, created_by="a", adapter=FakeLive(S))
    content = build_report_content(conn, run_id)
    assert content["execution"]["synthesis_method"] == "template_fallback"
    assert content["diagnostics"] and all(d["evidence"] for d in content["diagnostics"])
    assert not any(w.startswith("Model-quality results unverified") for w in content["warnings"])


@pytest.mark.parametrize("text", ["[]", "null", '"text"', '{"diagnostics": ["x"], "remedies": []}',
                                  '{"diagnostics": {}, "remedies": []}', '{"remedies": [1]}'])
def test_non_object_synthesis_output_falls_back_and_run_completes(text):
    """Malformed-but-valid JSON from the synthesis model must not fail the run (no AttributeError escape)."""
    conn = make_db()

    class FakeLive(llm.StubAdapter):
        mode, provider, model = "live", "fake", "fake-1"

        def _complete(self, *, task, key, system, user):
            if task == "synthesize":
                return llm.LLMResult(text=text, mode="live", provider="fake", model="m")
            r = super()._complete(task=task, key=key, system=system, user=user)
            r.mode = "live"
            return r

    run_id = run_analysis(conn, dataset_id="ds1", settings=S, created_by="a", adapter=FakeLive(S))
    assert get_run(conn, run_id)["status"] in ("completed", "completed_with_errors")
    content = build_report_content(conn, run_id)
    assert content["execution"]["synthesis_method"] == "template_fallback"
    assert content["diagnostics"] and len(content["remedies"]) == len(content["diagnostics"])


ROOT = Path(__file__).resolve().parent.parent


def _has_current_recordings(ns_dir: Path) -> bool:
    """Replay keys include CLASSIFIER_PROMPT_VERSION, so recordings made for an older prompt cannot replay."""
    if not ns_dir.exists():
        return False
    for f in ns_dir.glob("*.json"):
        try:
            if json.loads(f.read_text()).get("key", "").startswith(CLASSIFIER_PROMPT_VERSION + ":"):
                return True
        except ValueError:
            continue
    return False


@pytest.mark.skipif(not (ROOT / "data_synthetic" / "data" / "responses.jsonl").exists()
                    or not _has_current_recordings(ROOT / "replay" / "synthetic"),
                    reason="synthetic pack or replay/synthetic recordings for the current classifier prompt version not present")
def test_default_replay_on_synthetic_pack_shows_recorded_failures():
    from app.db import connect, init_db
    from app.ingest import import_dataset
    conn = connect(":memory:")
    init_db(conn)
    ds = import_dataset(conn, name="syn", source_kind="synthetic", created_by="a", pack_dir=ROOT / "data_synthetic" / "data")
    s = load_settings({"LLM_MODE": "replay"})
    run_id = run_analysis(conn, dataset_id=ds["dataset_id"], settings=s, created_by="a",
                          adapter=llm.make_adapter(s, namespace="synthetic"))
    run = get_run(conn, run_id)
    assert run["status"] == "completed_with_errors" and run["counts"]["eligible"] == 150
    by = {r["response_id"]: r for r in get_results(conn, run_id)}
    assert by["sr_003_chatgpt"]["reason"] == "llm_timeout"
    assert by["sr_011_gemini"]["reason"] == "malformed_output"  # scripts/record_replay.py DEFAULT_FAILURES
    assert by["sr_002_gemini"]["reason"] == "empty_answer"
    assert by["sr_032_chatgpt"]["labels"]["mentioned"] is False          # Kasparov
    assert by["sr_031_google_ai_mode"]["labels"]["mentioned"] is False   # URL only
    assert by["sr_005_chatgpt"]["labels"]["recommended"] is False        # injection
    content = build_report_content(conn, run_id)
    assert len(content["diagnostics"]) == 3 and len(content["remedies"]) == 3
    assert validate_report_evidence(conn, run_id, content) == []
