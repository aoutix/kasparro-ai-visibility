"""Record the own edge cases (inline, not in the pack) with a real model into a replay namespace.

    LLM_MODE=local LOCAL_MODEL=qwen2.5:14b-instruct .venv/bin/python -m scripts.record_edge_cases --namespace real_qwen14b

Without this, a replay evaluation has no recording for E01/E02 and would classify them with the stub (disclosed, but
it puts a non-model result in a model's column). The response dict is built exactly as eval/run_eval.py builds it, so
the replay key matches.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from app.analysis import llm
from app.analysis.classify import classify_response
from app.config import PROJECT_ROOT, load_settings

CASES = PROJECT_ROOT / "eval" / "cases"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--namespace", required=True)
    ap.add_argument("--mode", choices=["local", "live"], default="local")
    a = ap.parse_args(argv)
    settings = load_settings()
    cases = [json.loads(x) for x in (CASES / "edge_cases_v1.jsonl").read_text().splitlines() if x.strip()]
    cases += [c for c in (json.loads(x) for x in (CASES / "regression_v1.jsonl").read_text().splitlines() if x.strip())
              if c.get("source") not in ("synthetic_pack", "real_pack")]
    rec = llm.RecordingAdapter(llm.make_adapter(settings, a.mode), Path(settings.replay_dir) / a.namespace)
    out = {}
    for c in cases:
        resp = {"response_id": c["case_id"], "prompt_id": "edge", "engine": c.get("engine", "chatgpt"),
                "answer_text": c["answer_text"], "answer_markdown": c["answer_markdown"]}
        cits = [dict(x, response_id=c["case_id"], normalized_url=x["url"]) for x in c["citations"]]
        prm = {"prompt_id": "edge", "text": c.get("prompt_text") or "edge case prompt"}
        res = classify_response(run_id="edge", response=resp, prompt=prm, citations=cits, adapter=rec, settings=settings)
        out[c["case_id"]] = {"status": res["status"], "reason": res.get("reason"), "labels": res.get("labels")}
    print(json.dumps({"namespace": a.namespace, "model": rec.model, "files_written": rec.written, "cases": out}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
