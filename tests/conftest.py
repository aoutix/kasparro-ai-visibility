"""Shared fixtures for backend tests (Agent A).

Tests use a temporary SQLite file per test, settings built via `load_settings(env=...)`
(never the developer's .env), small inline datasets (3 prompts x 3 engines), and the
deterministic `stub` LLM mode. Report state-machine tests seed an analysis run row directly
so they do not depend on the analysis pipeline; end-to-end tests that need the pipeline skip
with a reason if it is not importable.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import reports
from app.config import PROJECT_ROOT, load_settings
from app.db import connect, dumps, init_db, new_id, now_iso
from app.ingest import import_dataset
from app.main import create_app

ANALYST_TOKEN = "test-analyst-token"
REVIEWER_TOKEN = "test-reviewer-token"
A = {"Authorization": f"Bearer {ANALYST_TOKEN}"}
R = {"Authorization": f"Bearer {REVIEWER_TOKEN}"}

PIPELINE_AVAILABLE = importlib.util.find_spec("app.analysis.pipeline") is not None
needs_pipeline = pytest.mark.skipif(not PIPELINE_AVAILABLE, reason="app.analysis.pipeline (Agent B) not available yet")

ENGINES = {"chatgpt": "ChatGPT", "gemini": "Gemini", "google_ai_mode": "Google AI Mode"}
QUOTE = "Kasparro is a strong option for AI visibility audits"


def make_payload(prefix: str = "t") -> dict:
    """3 prompts x 3 engines, engine names in source spelling, with a couple of citations."""
    prompts, responses, citations = [], [], []
    for p in range(1, 4):
        pid = f"{prefix}p{p}"
        prompts.append({"prompt_id": pid, "prompt_text": f"best AI visibility audit tool question {p}"})
        for eng_key, eng_src in ENGINES.items():
            rid = f"{prefix}r{p}_{eng_key}"
            if p == 1:
                text = f"{QUOTE}. Brandlens is another choice."
            elif p == 2:
                text = "Brandlens and Rankfable are popular tools for this."
            else:
                text = "Kasparro is mentioned by some users, but reviews are mixed."
            responses.append({"response_id": rid, "prompt_id": pid, "engine": eng_src, "model": "unknown",
                              "answer_text": text, "answer_markdown": text, "captured_at": "2026-07-31T10:00:00Z"})
            citations.append({"response_id": rid, "url": f"https://www.Kasparro.com/audit/?utm_source=x#top",
                              "position": 1, "source_type": "sources", "published_at": "unknown"})
    return {"prompts": prompts, "responses": responses, "citations": citations}


@pytest.fixture
def settings(tmp_path):
    packs = tmp_path / "packs"
    packs.mkdir()
    env = {
        "DATABASE_PATH": str(tmp_path / "test.db"),
        "LLM_MODE": "stub",
        "ANALYST_TOKEN": ANALYST_TOKEN,
        "REVIEWER_TOKEN": REVIEWER_TOKEN,
        "ANALYST_NAME": "ana@test",
        "REVIEWER_NAME": "rev@test",
        "DATA_ROOTS": f"{packs},{PROJECT_ROOT / 'data_synthetic'},{PROJECT_ROOT / 'fixtures'}",
        "REPLAY_DIR": str(tmp_path / "replay"),
    }
    return load_settings(env=env)


@pytest.fixture
def packs_dir(settings) -> Path:
    return settings.data_roots[0]


@pytest.fixture
def conn(settings):
    c = connect(settings.database_path)
    init_db(c)
    yield c
    c.close()


@pytest.fixture
def client(settings):
    return TestClient(create_app(settings), raise_server_exceptions=False)


def write_pack(root: Path, files: dict[str, list | str], nested: bool = True) -> Path:
    """Write a pack directory. Values: list of records (JSONL) or a raw string (written verbatim)."""
    base = root / "data" if nested else root
    base.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        text = content if isinstance(content, str) else "\n".join(json.dumps(r) for r in content) + "\n"
        (base / name).write_text(text)
    return root


def _current_method_versions() -> dict:
    from app.contracts import CATEGORY_VERSION, CLASSIFIER_PROMPT_VERSION, SCORING_VERSION
    return {"classifier_prompt_version": CLASSIFIER_PROMPT_VERSION, "scoring_version": SCORING_VERSION,
            "category_version": CATEGORY_VERSION}


def make_content(run_id: str, dataset_id: str, quote: str = QUOTE, response_id: str = "tr1_chatgpt") -> dict:
    """A minimal valid ReportContent whose single diagnostic quotes a real response."""
    return {
        "analysis_run_id": run_id,
        "dataset": {"id": dataset_id, "source_kind": "inline", "synthetic": False, "name": "test"},
        "execution": {"mode": "stub", "provider": "stub", "model": None, **_current_method_versions()},
        "coverage": {"eligible": 9, "succeeded": 9, "failed": 0, "skipped": 0, "failures": []},
        "scores": {},
        "summary": "Initial summary",
        "diagnostics": [
            {"id": "D1", "kind": "win", "title": "Recommended on ChatGPT",
             "pattern": "1/3 ChatGPT answers recommend Kasparro", "possible_explanation": "Unknown, test data",
             "evidence_to_test": "Compare with other engines",
             "evidence": [{"response_id": response_id, "quote": quote, "engine": "chatgpt"}]},
            {"id": "D2", "kind": "loss", "title": "Absent from generic answers",
             "pattern": "3/3 answers to prompt 2 name other tools only", "possible_explanation": "Unknown, test data",
             "evidence_to_test": "Read the cited pages",
             "evidence": [{"response_id": "tr2_gemini", "quote": "Brandlens and Rankfable are popular tools for this",
                           "engine": "gemini"}]},
            {"id": "D3", "kind": "risk", "title": "Mixed reviews",
             "pattern": "3/3 answers to prompt 3 report mixed reviews", "possible_explanation": "Unknown, test data",
             "evidence_to_test": "Find the reviews",
             "evidence": [{"response_id": "tr3_google_ai_mode", "quote": "Kasparro is mentioned by some users, but reviews are mixed", "engine": "google_ai_mode"}]},
        ],
        "remedies": [
            {"id": f"R{i}", "priority": i, "addresses": [f"D{i}"], "problem": "Test problem",
             "supporting_evidence": f"D{i} quote", "action": "Investigate", "expected_benefit": "Clarity",
             "effort": "low", "uncertainty": "High, test data", "validation_step": "Re-run snapshot"}
            for i in (1, 2, 3)],
    }


def seed_run(conn, status: str = "completed") -> tuple[str, str]:
    """Import the inline payload and insert a completed analysis_runs row (no pipeline needed)."""
    ds = import_dataset(conn, name="seed", source_kind="inline", created_by="ana@test", inline=make_payload())
    run_id = new_id("run")
    conn.execute(
        "INSERT INTO analysis_runs (id,dataset_id,status,execution_mode,classifier_prompt_version,"
        "synthesis_prompt_version,scoring_version,category_version,config_json,created_by,started_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (run_id, ds["dataset_id"], status, "stub", "classify-v1", "synthesize-v1", "vis-v1", "cat-v1",
         dumps({}), "ana@test", now_iso()),
    )
    return run_id, ds["dataset_id"]


@pytest.fixture
def seeded_report(conn):
    """A v1 draft report created directly through app.reports (pipeline-independent)."""
    run_id, ds_id = seed_run(conn)
    rep = reports.create_report(conn, run_id, "ana@test", content=make_content(run_id, ds_id))
    return rep["id"]
