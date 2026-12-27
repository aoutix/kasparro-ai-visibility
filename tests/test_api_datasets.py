"""POST /datasets and GET /datasets/{id} through the HTTP API."""
from __future__ import annotations

from tests.conftest import A, make_payload, write_pack


def _post(client, **body):
    return client.post("/datasets", headers=A, json={"name": "t", "source_kind": "inline", **body})


def test_inline_import_201_and_get(client):
    r = _post(client, **make_payload())
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["counts"]["responses"]["new"] == 9
    g = client.get(f"/datasets/{body['id']}", headers=A)
    assert g.status_code == 200 and g.json()["id"] == body["id"]


def test_reimport_reused_and_conflict(client):
    assert _post(client, **make_payload()).status_code == 201
    again = _post(client, **make_payload()).json()
    assert again["counts"]["responses"] == {"new": 0, "reused": 9, "rejected": 0}
    changed = make_payload()
    changed["responses"][0]["answer_text"] = "different"
    res = _post(client, **changed).json()
    assert res["counts"]["responses"]["rejected"] == 1
    assert res["errors"][0]["code"] == "duplicate_conflict"


def test_zero_valid_records_422(client):
    r = _post(client, prompts=[{"prompt_id": "p", "text": "q"}],
              responses=[{"response_id": "r", "prompt_id": "missing", "engine": "chatgpt", "answer_text": "x"}])
    assert r.status_code == 422 and r.json()["error"]["code"] == "no_valid_records"
    assert r.json()["error"]["details"]["errors"][0]["code"] == "unknown_prompt"


def test_path_outside_roots_403(client):
    r = client.post("/datasets", headers=A, json={"name": "t", "source_kind": "fixture", "pack_path": "/etc"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "path_not_allowed"


def test_pack_path_import(client, packs_dir):
    p = make_payload()
    write_pack(packs_dir / "ok", {"prompts.jsonl": p["prompts"], "responses.jsonl": p["responses"],
                                  "citations.jsonl": p["citations"]})
    r = client.post("/datasets", headers=A, json={"name": "t", "source_kind": "fixture", "pack_path": str(packs_dir / "ok")})
    assert r.status_code == 201 and r.json()["counts"]["citations"]["new"] == 9


def test_both_or_neither_source_422(client):
    assert client.post("/datasets", headers=A, json={"name": "t", "source_kind": "inline"}).status_code == 422


def test_synthetic_mismatch_422(client):
    p = make_payload()
    p["prompts"][0]["synthetic"] = True
    r = client.post("/datasets", headers=A, json={"name": "t", "source_kind": "real_pack", **p})
    assert r.status_code == 422 and r.json()["error"]["code"] == "synthetic_mismatch"


def test_missing_dataset_404(client):
    assert client.get("/datasets/ds_missing", headers=A).status_code == 404
    r = client.post("/analyses", headers=A, json={"dataset_id": "ds_missing", "mode": "stub"})
    assert r.status_code in (404, 503)


def test_analysis_mode_not_allowed(client):
    ds = _post(client, **make_payload()).json()["id"]
    r = client.post("/analyses", headers=A, json={"dataset_id": ds, "mode": "live"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "mode_not_allowed"


def test_nul_byte_in_pack_path_is_a_422_not_a_500(client):
    r = client.post("/datasets", headers=A, json={"name": "t", "source_kind": "fixture", "pack_path": "fixtures/\u0000x"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_pack_path"


def test_non_utf8_line_is_a_record_error_and_bom_is_tolerated(client, packs_dir):
    import json as _json
    p = make_payload()
    write_pack(packs_dir / "bytes", {"prompts.jsonl": p["prompts"], "citations.jsonl": p["citations"]})
    lines = [_json.dumps(r).encode() for r in p["responses"]]
    lines[0] = b"\xef\xbb\xbf" + lines[0]                     # UTF-8 BOM on the first line: tolerated
    lines[4] = lines[4].replace(b"Brandlens", b"Brand\xfflens")   # invalid UTF-8 on line 5: that record only
    (packs_dir / "bytes" / "data" / "responses.jsonl").write_bytes(b"\n".join(lines) + b"\n")
    r = client.post("/datasets", headers=A, json={"name": "t", "source_kind": "fixture", "pack_path": str(packs_dir / "bytes")})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["counts"]["responses"]["new"] == 8
    assert any(e["code"] == "invalid_utf8" and e["line"] == 5 for e in body["errors"])
