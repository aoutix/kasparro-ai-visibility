"""Build eval/LABEL_REVIEW_SHEET.md: every gold label with its evidence and the full answer, for a human spot-check.

    .venv/bin/python -m scripts.make_review_sheet

The sheet shows only the GOLD labels (what the system is graded against), never system output, so the reviewer
checks the labels on their own merits. Tick a box per case and write a note where you disagree; a changed label
should be edited in the label file and the evaluation re-run.
"""
from __future__ import annotations

import json
from pathlib import Path

from app.config import PROJECT_ROOT

CASES = PROJECT_ROOT / "eval" / "cases"
PACK = PROJECT_ROOT / "pack" / "data"
OUT = PROJECT_ROOT / "eval" / "LABEL_REVIEW_SHEET.md"
LABEL_FILES = [("real_labels_v1.jsonl", "purposive (tuning/final)"), ("real_labels_blind_v1.jsonl", "blind random")]


def _jl(p: Path) -> list[dict]:
    return [json.loads(x) for x in p.read_text().splitlines() if x.strip()]


def main() -> int:
    responses = {r["response_id"]: r for r in _jl(PACK / "responses.jsonl")}
    prompts = {p["prompt_id"]: p for p in _jl(PACK / "prompts.jsonl")}
    L = ["# Label review sheet (for Aditya)", "",
         "Every gold label below was written by an AI subagent. The evaluation grades the system against these labels, so "
         "a wrong label makes the reported accuracy wrong. For each case: read the question and the answer (expand "
         "\"Full answer\"), check the labels and the quotes, then tick one box. Rules for each label: `eval/README.md` "
         "(\"Ambiguities resolved\"). Where you disagree, edit the case in its label file and re-run "
         "`python -m eval.run_eval --pack real --mode replay --compare rules,replay:real_qwen14b,replay:real_qwen7b,replay:real_llama8b`.",
         "", "Priority: the cases the blind labeller called ambiguous are marked **[check first]**.", ""]
    ambiguous = {"BL02", "BL08", "BL03", "BL05", "BL09", "BL10", "BL16"}
    n = 0
    for fname, kind in LABEL_FILES:
        cases = _jl(CASES / fname)
        L += [f"## {fname} ({kind}, n={len(cases)})", ""]
        for c in cases:
            n += 1
            e = c["expected"]
            r = responses[c["response_id"]]
            q = prompts.get(c["prompt_id"], {}).get("text") or c.get("prompt_text")
            flag = " **[check first]**" if c["case_id"] in ambiguous else ""
            L += [f"### {c['case_id']} - {c['engine']} - {c['prompt_id'].rsplit(':', 1)[-1]} ({c['split']}){flag}", "",
                  f"**Question:** {q}", "",
                  f"**Gold labels:** mentioned={e['mentioned']}, recommended={e['recommended']}, negative={e['negative']}, "
                  f"position={e['position']}, own_domain_cited={e['own_domain_cited']}, Kaspr confusion="
                  f"{e.get('entity_confusion_kaspr')}, score={c['expected_score']} ({c.get('score_working')})", "",
                  f"**Competitors:** {', '.join(e.get('competitors') or []) or 'none'}", ""]
            if c.get("evidence"):
                L.append("**Quotes behind the labels:**")
                for ev in c["evidence"]:
                    L.append(f"- {ev['label']}: \"{ev['quote']}\"")
                L.append("")
            if c.get("label_notes"):
                L += [f"**Labeller's reasoning:** {c['label_notes']}", ""]
            L += ["<details><summary>Full answer</summary>", "", "~~~~text", (r.get("answer_text") or "").strip(), "~~~~",
                  "", "</details>", "",
                  "- [ ] Agree with all labels", "- [ ] Disagree (note which label and why):", "", "---", ""]
    audit = _jl(CASES / "kaspr_audit_v1.jsonl")
    L += [f"## kaspr_audit_v1.jsonl (Kaspr confusion only, n={len(audit)})", "",
          "Kaspr is a different product (LinkedIn contact data). Confusion = the answer gives Kaspr information as if it were "
          "Kasparro, answers about Kaspr instead, or hedges \"if you mean Kaspr\" and then gives Kaspr facts. Citing Kaspr "
          "pages only, or only saying \"not Kaspr\", is not confusion.", "",
          "| response | engine | prompt | label | confusion | quote | agree? |", "|---|---|---|---|---|---|---|"]
    for a in audit:
        quote = (a.get("quotes") or [""])[0].replace("|", "\\|").replace("\n", " ")[:160]
        L.append(f"| {a['response_id'][:8]} | {a['engine']} | {a['prompt_id'].rsplit(':', 1)[-1]} | {a['kaspr_kind']} | "
                 f"{a['entity_confusion_kaspr']} | {quote} | [ ] |")
    L.append("")
    OUT.write_text("\n".join(L))
    print(f"wrote {OUT} ({n} labelled cases + {len(audit)} Kaspr audit rows)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
