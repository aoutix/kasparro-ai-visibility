"""Offline integrity check for the supplied pack when PACK_MANIFEST.json is absent.

Runs the same relationship checks as the pack's tools/check_pack.py (which needs PACK_MANIFEST.json for checksums)
and prints SHA-256 of every file so the copy used here is identifiable.

    .venv/bin/python -I scripts/verify_pack.py pack
"""
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path


def main(root: Path) -> int:
    rows = lambda n: [json.loads(s) for s in (root / n).read_text(encoding="utf-8").splitlines() if s.strip()]
    problems = []
    for p in sorted(root.rglob("*")):
        if p.is_file():
            print(hashlib.sha256(p.read_bytes()).hexdigest(), p.relative_to(root))
    ps, rs, cs = rows("data/prompts.jsonl"), rows("data/responses.jsonl"), rows("data/citations.jsonl")
    pids, rids = {p["prompt_id"] for p in ps}, {r["response_id"] for r in rs}
    checks = [
        (len(ps) == 50 and len(rs) == 150, "50 prompts / 150 responses"),
        (len(pids) == len(ps), "unique prompt ids"), (len(rids) == len(rs), "unique response ids"),
        (len({c["citation_id"] for c in cs}) == len(cs), "unique citation ids"),
        (all(r["prompt_id"] in pids for r in rs), "responses reference known prompts"),
        (all(c["response_id"] in rids for c in cs), "citations reference known responses"),
        (all(r["answer_text"] and r["engine"] in ("aimode", "gemini", "chatgpt") for r in rs), "answer_text present, engine valid"),
        (all(n == 1 for n in Counter((r["prompt_id"], r["engine"]) for r in rs).values()), "one response per prompt-engine pair"),
        (all(sum(r["prompt_id"] == pid for r in rs) == 3 for pid in pids), "three engines per prompt"),
    ]
    for ok, name in checks:
        print(("PASS " if ok else "FAIL ") + name)
        if not ok:
            problems.append(name)
    print(f"prompts={len(ps)} responses={len(rs)} citations={len(cs)}")
    manifest = root / "PACK_MANIFEST.json"
    print("PACK_MANIFEST.json:", "present" if manifest.exists() else "ABSENT from the shared Drive folder; checksums cannot be compared")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main(Path(sys.argv[1] if len(sys.argv) > 1 else "pack")))
