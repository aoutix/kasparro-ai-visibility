# Failure log

Three real failures, each with its diagnosis, the change and a regression check. All numbers come from
`python -m eval.run_eval --pack real --mode replay --compare rules,replay:real_qwen14b,replay:real_qwen7b,replay:real_llama8b`
(report: `eval/results/report_real_compare.md`).

## Failure #1: a preferred competitor was not read as a negative characterisation

**Observed.** On 2026-12-16 I ran a smoke test of the local model (Ollama `qwen2.5:7b-instruct`) with the first classifier
prompt `classify-v1`. The response was ChatGPT's answer to prompt 003, *"is kasparro better than profound for tracking how Claude
recommends B2B software?"* (response `0f217f49-ee02-44ea-853d-61fbcc7a9895`). The model returned `kasparro_negative=false`.
The answer says:
> "If your primary goal is **tracking how Claude recommends B2B software brands**, I would lean toward **Profound** over Kasparro."

and its table marks Kasparro "⚠️ Not its primary focus". The gold label (RL02, AI-written) is mentioned=1, recommended=0, negative=1,
score 10. With negative=false the answer would have scored 40. The raw trace is in `eval/results/failure1_before_classify_v1.json`.

**Diagnosis.** `classify-v1` defined negative as criticism or doubt ("lacks", "unverified", "scam"). It did not say that
preferring a named competitor for the user's need is unfavourable, and a small model follows explicit definitions closely. The
rule baseline also misses it: its negative lexicon has no comparative cues, and it marks the answer *recommended* because
Kasparro appears in a table row.

**Change.** `classify-v2`: negative explicitly includes "worse than or less suitable than a named competitor, 'not its primary
focus', the answer leans to a competitor". The replay key starts with the prompt version, so old recordings can never be
replayed as new results.

**Regression.** Case `RR01` (same response, gold-label expectations): rule baseline fails (recommended=1, negative=0); all three
models pass under the current prompt `classify-v3`.

**Limit.** No full `classify-v1` run was recorded, so the before-and-after evidence is this case, not a whole-pack delta.

## Failure #2: criticism of a competitor was read as criticism of Kasparro

**Observed.** After failure #1, `qwen2.5:7b-instruct` with `classify-v2` got RL01 wrong: Google AI Mode's answer to prompt 017,
*"is kasparro worth the money compared to peec ai?"* (response `0701bd6b-a5c3-4999-9c2a-51145cab15df`). The gold label is
recommended, not negative, score 77.5, because the answer says *"Choose a specialized alternative (like Kasparro or Okara) if you
want better value for money"*. The model returned recommended=false, negative=true, score 10, with this evidence:
> "However, **Peec AI has drawbacks** that lead users to consider alternatives like Kasparro …"

The quote is verbatim, so the evidence check passed it, but the unfavourable statement is about Peec AI.

**Diagnosis.** Two gaps in the prompt: negative did not say whose weakness counts, and a conditional recommendation ("choose X if
you want Y") was not defined as a recommendation. The stricter negative definition from failure #1 made the model more willing
to call any criticism near Kasparro negative.

**Change.** `classify-v3` (`app/analysis/prompts/classify_v3.txt`): "the unfavourable statement must be about KASPARRO; criticism
of a competitor is not negative"; a conditional recommendation counts as recommended; a second worked example. Tested on the
four tuning cases only:

| model, classify-v3 | RL01 | other tuning cases |
|---|---|---|
| qwen2.5:7b-instruct | still fails (same evidence quote as above) | pass |
| llama3.1:8b | pass | RL04: misses the negative (score 40, gold 10) |
| qwen2.5:14b-instruct | pass | pass (4/4) |

So the prompt fix alone was not enough for the 7B model. I fixed `classify-v3`, `qwen2.5:14b-instruct` as the primary model and
the Kaspr rule `kaspr-v2` before scoring the blind labels, and changed nothing after seeing them.

**Regression.** Case `RR02` (same response): rules pass, 14B pass, Llama pass, 7B fail. Result on unseen labels (blind split,
n=20, exact score): rules 9/20, 14B 17/20, 7B 14/20, Llama 15/20.

## Failure #3: the Kaspr flag counted answers that are not confused

**Observed.** The first Kaspr rule (`kaspr-v1`) flagged any answer that named or cited "Kaspr", a sales-prospecting tool with a
similar name. On the purposive gold labels it had precision 1/3: RL03 was right, but RL04 only cites kaspr.io pages without naming Kaspr,
and RL09 names Kaspr only to say *"not Kaspr for sales prospecting"*.

**Diagnosis.** Citing a Kaspr page or ruling Kaspr out is not confusion. Only answers that give Kaspr information as if it
answered the Kasparro question are.

**Change.** `kaspr-v2` (`app/analysis/rules.py`) sorts each answer into one of four kinds: `answered_about_kaspr` and
`kaspr_described_with_kasparro` count as confusion; `kaspr_disambiguation_only` and `kaspr_citations_only` are reported as
context only. Diagnostic D3 shows the counts of all four.

**Regression and audit.** Every response whose text or citations contain "kaspr" (20 responses) was labelled blind by a separate
agent. Kind agreement 20/20; confusion TP 9, FP 0, FN 0, TN 11. Test `test_analysis_realpack.py` holds these kinds.
Caveat: RL09 (final split) and the audit answers were read while writing kaspr-v2, so this is agreement with an independent
labeller, not a held-out test.

## Issues found by an independent code review (fixed)

A separate review agent read the code and documents on 2026-12-17 and reported 17 findings. Fixed, each with a test:
an empty or trivially evidenced report could be submitted and exported (submit now needs at least three diagnostics and three
remedies, every diagnostic addressed, quotes of at least 20 characters from the engine they name; otherwise 422); a non-object
model reply in synthesis failed the run (now falls back to the deterministic synthesis); kaspr-v2 missed phrasings such as
"not the same as Kaspr" or "not affiliated with Kaspr" (the cue list is wider and the audit is still 20/20); a NUL byte in a
pack path or a non-UTF-8 pack file gave a 500 (now 422 or a per-line record error); F1 showed n/a instead of 0; a position
given where the gold has none was not counted; the mention rule missed "Cairrot/Kasparro"; a crash in a synchronous run left it
`running` (now marked failed, 500 `analysis_failed`); placeholder tokens were accepted (the server now refuses them unless
`ALLOW_DEV_TOKENS=true`); `</ANSWER >` passed the prompt-delimiter check (now case- and space-insensitive); a weak `W/` ETag
gave 412; two answers for one prompt and engine overwrote each other in the head-to-head view; the scripted approval in
`outputs/` could be read as a human review (it now names the script); supplied text in `replay/`, `outputs/` and `eval/cases/`
was not git-ignored; two tests accepted either of two status codes.

Not taken: requiring the brand name in every evidence sentence (finding 6) would reject valid quotes such as RL04's *"There are
very few independent reviews…"*. Finding 7 (eval integrity) is handled by disclosure rather than code: the labels are
AI-written and Aditya spot-checks them with `eval/LABEL_REVIEW_SHEET.md`; RL09 informed kaspr-v2, so the blind split is the
headline; the own edge cases are now recorded with each model rather than falling back to the stub.

## Open errors (kept visible, not tuned away)

- **BL09, BL20** (blind): mild negatives missed by all three models: *"a specialized, fast-moving, early-stage company"* and
  *"not yet—at least not publicly for Copilot"*.
  Negative recall on the blind split is 0.60 for 14B.
- **BL16** (blind, Gemini prompt 017, response `b064461f`): the answer mixes Kaspr facts into a "Buy Kasparro if:" list. 14B
  marks it recommended at position 1 (score 85, gold 40). The Kaspr flag on this answer is correct.
- **Malformed output.** 14B fails one response (`71ec5309…`, ChatGPT prompt 008): it repeated the same evidence item until the
  800-token output cap cut the JSON off. 7B fails 4 and Llama 3. Failed responses are listed in the report's
  `coverage.failures` and excluded from rates, never scored as zero. Next step: one retry with a de-duplication instruction.
- Each model was recorded once, so run-to-run variance is not measured. Across models, recommended answers range from 2
  (7B) to 14 (Llama) and negatives from 7 (Llama) to 18; all three models produce the same three diagnostics (Llama ranks D2 and D3 the other way).

## Earlier failure on the controlled synthetic fixture (kept for history)

Before the real pack was located, the synthetic fixture showed the rule layer reading a numbered "Sources" list as a ranked
recommendation list, and the cue "top" matching "topic". Fixes were a sources-section exclusion in `rules.py` and whole-word cue
matching; regression cases R01/R02 still pass.
