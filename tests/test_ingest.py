"""Ingestion: alias mapping, per-record validation, duplicate policy, atomicity, path rules."""
from __future__ import annotations

import json

import pytest

from app.ingest import IngestError, import_dataset, normalize_url, resolve_pack_dir
from tests.conftest import PROJECT_ROOT, make_payload, write_pack


def _count(conn, table):
    return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def _codes(result):
    return [e["code"] for e in result["errors"]]


def test_inline_import_maps_aliases_and_keeps_raw(conn):
    res = import_dataset(conn, name="x", source_kind="inline", created_by="a", inline=make_payload())
    assert res["counts"]["prompts"]["new"] == 3
    assert res["counts"]["responses"]["new"] == 9
    assert res["counts"]["citations"]["new"] == 9
    assert res["errors"] == []
    row = conn.execute("SELECT * FROM responses WHERE response_id='tr1_google_ai_mode'").fetchone()
    assert row["engine"] == "google_ai_mode"
    assert row["model"] is None                              # "unknown" is not invented into a value
    assert json.loads(row["raw_json"])["engine"] == "Google AI Mode"   # original kept verbatim
    cit = conn.execute("SELECT * FROM citations WHERE response_id='tr1_chatgpt'").fetchone()
    assert cit["normalized_url"] == "https://www.kasparro.com/audit"
    assert cit["domain"] == "kasparro.com"
    assert cit["source_location"] == "sources_panel"
    assert cit["published_at"] is None


def test_normalize_url():
    assert normalize_url("HTTPS://WWW.Example.COM/a/b/?utm_medium=x&q=1#frag") == ("https://www.example.com/a/b?q=1", "example.com")
    with pytest.raises(ValueError):
        normalize_url("not a url")


def test_per_record_errors_do_not_block_valid_records(conn, packs_dir):
    p = make_payload()
    responses = "\n".join(json.dumps(r) for r in p["responses"])
    bad_lines = "\n".join([
        "{this is not json",
        json.dumps({"response_id": "x_missing", "engine": "chatgpt", "answer_text": "hi"}),       # missing prompt_id
        json.dumps({"response_id": "x_engine", "prompt_id": "tp1", "engine": "Perplexity", "answer_text": "hi"}),
        json.dumps({"response_id": "x_prompt", "prompt_id": "nope", "engine": "gemini", "answer_text": "hi"}),
    ])
    write_pack(packs_dir / "mixed", {"prompts.jsonl": p["prompts"], "responses.jsonl": responses + "\n" + bad_lines + "\n",
                                     "citations.jsonl": p["citations"] + [{"response_id": "ghost", "url": "https://a.com"}]})
    res = import_dataset(conn, name="m", source_kind="fixture", created_by="a", pack_dir=packs_dir / "mixed")
    assert res["counts"]["responses"]["new"] == 9
    codes = _codes(res)
    assert {"malformed_json", "missing_field", "unknown_engine", "unknown_prompt", "unknown_response"} <= set(codes)
    malformed = next(e for e in res["errors"] if e["code"] == "malformed_json")
    assert malformed["file"] == "responses.jsonl" and malformed["line"] == 10


def test_zero_valid_records_rolls_back(conn):
    payload = {"prompts": [{"prompt_id": "p", "text": "q"}],
               "responses": [{"response_id": "r", "prompt_id": "p", "engine": "bing", "answer_text": "x"}]}
    with pytest.raises(IngestError) as exc:
        import_dataset(conn, name="z", source_kind="inline", created_by="a", inline=payload)
    assert exc.value.code == "no_valid_records" and exc.value.status == 422
    assert _count(conn, "datasets") == 0 and _count(conn, "prompts") == 0


def test_identical_reimport_is_reused_not_duplicated(conn):
    first = import_dataset(conn, name="1", source_kind="inline", created_by="a", inline=make_payload())
    before = {t: _count(conn, t) for t in ("prompts", "responses", "citations")}
    second = import_dataset(conn, name="2", source_kind="inline", created_by="a", inline=make_payload())
    assert second["counts"]["responses"] == {"new": 0, "reused": 9, "rejected": 0}
    assert second["counts"]["citations"]["reused"] == 9
    assert {t: _count(conn, t) for t in before} == before
    assert second["dataset_id"] != first["dataset_id"]
    links = conn.execute("SELECT COUNT(*) FROM dataset_responses WHERE dataset_id=? AND link='reused'",
                         (second["dataset_id"],)).fetchone()[0]
    assert links == 9


def test_conflicting_content_is_rejected(conn):
    import_dataset(conn, name="1", source_kind="inline", created_by="a", inline=make_payload())
    changed = make_payload()
    changed["responses"][0]["answer_text"] = "Tampered answer"
    res = import_dataset(conn, name="2", source_kind="inline", created_by="a", inline=changed)
    assert res["counts"]["responses"] == {"new": 0, "reused": 8, "rejected": 1}
    assert "duplicate_conflict" in _codes(res)
    stored = conn.execute("SELECT answer_text FROM responses WHERE response_id='tr1_chatgpt'").fetchone()[0]
    assert stored != "Tampered answer"                       # original never overwritten


def test_duplicate_within_payload(conn):
    p = make_payload()
    p["responses"].append(dict(p["responses"][0]))
    res = import_dataset(conn, name="d", source_kind="inline", created_by="a", inline=p)
    assert res["counts"]["responses"]["new"] == 9
    assert _codes(res).count("duplicate_in_payload") == 1


def test_path_outside_data_roots(settings):
    with pytest.raises(IngestError) as exc:
        resolve_pack_dir("/etc", settings.data_roots)
    assert exc.value.status == 403 and exc.value.code == "path_not_allowed"
    with pytest.raises(IngestError) as exc:
        resolve_pack_dir(str(settings.data_roots[0] / ".." / ".."), settings.data_roots)
    assert exc.value.code == "path_not_allowed"


def test_flat_layout_and_run_json(conn, packs_dir):
    p = make_payload()
    write_pack(packs_dir / "flat", {"prompts.jsonl": p["prompts"], "responses.jsonl": p["responses"],
                                    "run.json": json.dumps({"captured": "2026-07-31", "locale": "en-IN"})}, nested=False)
    res = import_dataset(conn, name="f", source_kind="fixture", created_by="a", pack_dir=packs_dir / "flat")
    assert res["counts"]["responses"]["new"] == 9
    meta = conn.execute("SELECT run_meta_json FROM datasets WHERE id=?", (res["dataset_id"],)).fetchone()[0]
    assert json.loads(meta)["locale"] == "en-IN"


def test_missing_required_file(conn, packs_dir):
    write_pack(packs_dir / "nofile", {"prompts.jsonl": make_payload()["prompts"]})
    with pytest.raises(IngestError) as exc:
        import_dataset(conn, name="n", source_kind="fixture", created_by="a", pack_dir=packs_dir / "nofile")
    assert exc.value.code == "missing_files"


def test_synthetic_records_cannot_be_labelled_real(conn):
    p = make_payload()
    p["responses"][0]["synthetic"] = True
    with pytest.raises(IngestError) as exc:
        import_dataset(conn, name="s", source_kind="real_pack", created_by="a", inline=p)
    assert exc.value.code == "synthetic_mismatch"


def test_synthetic_pack_imports_if_present(conn, settings):
    pack = PROJECT_ROOT / "data_synthetic"
    if not (pack / "data" / "responses.jsonl").exists():
        pytest.skip("synthetic pack (Agent C) not generated yet")
    res = import_dataset(conn, name="syn", source_kind="synthetic", created_by="a",
                         pack_dir=resolve_pack_dir(str(pack), settings.data_roots))
    assert res["counts"]["responses"]["new"] + res["counts"]["responses"]["reused"] > 0
