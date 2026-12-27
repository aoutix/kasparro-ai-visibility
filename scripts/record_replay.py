"""Record replay files by running classification over a dataset with a chosen adapter.

    python -m scripts.record_replay --dataset-dir data_synthetic --mode stub  --namespace synthetic
    python -m scripts.record_replay --dataset-dir pack          --mode live  --namespace real   # needs ANTHROPIC_API_KEY
    python -m scripts.record_replay --dataset-dir pack          --mode local --namespace real_qwen14b --resume   # Ollama; LOCAL_MODEL=qwen2.5:14b-instruct

The pack is imported into a throw-away in-memory DB with the SAME ingest + alias mapping as the API, then every
response goes through the SAME classify_response code path with a RecordingAdapter wrapped around the chosen adapter.
Each file stores recorded_mode/provider/model, so replay output is honestly labelled (e.g. "recorded from stub")
until a live recording exists. Responses that need no model call (empty or no Kasparro mention) produce no file.

Failure replays: by default, for the synthetic namespace, two responses are overwritten with recorded failures so
replay mode demonstrates failure paths end-to-end (see DEFAULT_FAILURES). Override with --fail ID:timeout
(repeatable) or disable with --no-failures.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

from app.analysis import llm
from app.analysis.classify import replay_key
from app.analysis.pipeline import _load_dataset, classify_response
from app.config import PROJECT_ROOT, load_settings
from app.db import connect, init_db
from app.ingest import import_dataset

# Synthetic response ids whose replay is a recorded FAILURE (both mention Kasparro, so a model call is made):
DEFAULT_FAILURES = {"sr_003_chatgpt": "timeout", "sr_011_gemini": "malformed"}
MALFORMED_TEXT = "I think Kasparro is probably recommended here, but I cannot produce JSON right now."


def _pack_dir(d: Path) -> Path:
    for cand in (d, d / "data"):
        if (cand / "responses.jsonl").exists():
            return cand
    sys.exit(f"no responses.jsonl under {d} or {d / 'data'}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dataset-dir", required=True)
    ap.add_argument("--mode", choices=["stub", "live", "local"], default="stub")
    ap.add_argument("--namespace", default="synthetic")
    ap.add_argument("--source-kind", default=None, help="defaults to 'synthetic' for data_synthetic, else 'real_pack'")
    ap.add_argument("--fail", action="append", default=[], help="RESPONSE_ID:timeout|malformed|provider_error|empty")
    ap.add_argument("--no-failures", action="store_true")
    ap.add_argument("--clean", action="store_true", help="delete the namespace directory first")
    ap.add_argument("--resume", action="store_true",
                    help="skip responses that already have a successful recording for the current prompt version")
    ap.add_argument("--only", action="append", default=[],
                    help="record only these response ids (repeatable); used to try a prompt on the tuning cases")
    a = ap.parse_args(argv)

    settings = load_settings()
    src = Path(a.dataset_dir)
    src = src if src.is_absolute() else PROJECT_ROOT / src
    pack = _pack_dir(src)
    kind = a.source_kind or ("synthetic" if "synthetic" in str(src) else "real_pack")
    out_dir = Path(settings.replay_dir) / a.namespace
    if a.clean and out_dir.exists():
        shutil.rmtree(out_dir)

    conn = connect(":memory:")
    init_db(conn)
    imp = import_dataset(conn, name=f"record:{pack.name}", source_kind=kind, created_by="record_replay", pack_dir=pack)
    ds, responses, prompts, cits = _load_dataset(conn, imp["dataset_id"])
    if a.only:
        wanted = set(a.only)
        responses = [r for r in responses if r["response_id"] in wanted]
        if len(responses) != len(wanted):
            sys.exit(f"--only: {len(wanted) - len(responses)} id(s) not in the dataset")

    if a.resume:
        def done(r):
            p = out_dir / llm.replay_filename(replay_key(r))
            if not p.exists():
                return False
            rec = json.loads(p.read_text())
            return "error" not in rec and bool(rec.get("text"))
        before = len(responses)
        responses = [r for r in responses if not done(r)]
        print(f"--resume: {before - len(responses)} responses already recorded; {len(responses)} to go", file=sys.stderr)

    inner = llm.make_adapter(settings, a.mode)
    rec = llm.RecordingAdapter(inner, out_dir)
    stats: dict[str, int] = {}
    for r in responses:
        out = classify_response(run_id="record", response=r, prompt=prompts.get(r["prompt_id"]),
                                citations=cits.get(r["response_id"], []), adapter=rec, settings=settings)
        k = out["status"] if out["status"] != "failed" else f"failed:{out['reason']}"
        stats[k] = stats.get(k, 0) + 1

    failures = {} if a.no_failures else (dict(DEFAULT_FAILURES) if a.namespace == "synthetic" else {})
    for f in a.fail:
        rid, _, kind_ = f.rpartition(":")
        failures[rid] = kind_
    by_id = {r["response_id"]: r for r in responses}
    applied = {}
    for rid, kind_ in failures.items():
        if rid not in by_id:
            print(f"warning: failure id {rid} not in dataset; skipped", file=sys.stderr)
            continue
        key = replay_key(by_id[rid])
        p = out_dir / llm.replay_filename(key)
        if not p.exists():
            print(f"warning: {rid} has no model call (no mention / empty); failure replay not written", file=sys.stderr)
            continue
        recd = json.loads(p.read_text())
        recd.pop("text", None)
        recd.update(recorded_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    note="deliberate failure replay for testing failure paths")
        if kind_ == "malformed":
            recd["text"] = MALFORMED_TEXT
            recd.pop("error", None)
        elif kind_ == "empty":
            recd["text"] = ""
        else:
            recd["error"] = kind_
        p.write_text(json.dumps(recd, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
        applied[rid] = kind_
    print(json.dumps({"namespace": a.namespace, "dir": str(out_dir), "recorded_mode": inner.mode,
                      "files_written": rec.written, "responses": len(responses), "classification": stats,
                      "failure_replays": applied}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
