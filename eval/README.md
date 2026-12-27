# Evaluation harness

**Primary target: the REAL Kasparro pack (`pack/data`, 31 Jul 2026 snapshot).** Gold labels:
- `cases/real_labels_v1.jsonl`: 10 purposive cases (tuning 4 / final 6), chosen to cover required situations;
- `cases/real_labels_blind_v1.jsonl`: 20 cases from a seeded stratified random draw (`cases/blind_selection_v1.json`), labelled
  by a separate agent that never saw any system output, and never used for tuning;
- `cases/kaspr_audit_v1.jsonl`: every response containing "kaspr" (20), labelled blind for Kaspr entity confusion only;
- `cases/edge_cases_v1.jsonl`: the 2 own edge cases; `cases/regression_v1.jsonl`: regression cases for logged failures.

All labels were written by AI subagents (Claude Opus) for the candidate, who spot-checks them with
`eval/LABEL_REVIEW_SHEET.md` (`python -m scripts.make_review_sheet`). The synthetic stand-in pack (`data_synthetic/`) is only a
controlled fixture (`--pack synthetic`). Stub results say nothing about model quality; only a real-model run (local model, or a
replay of one) does.

## One command

```
.venv/bin/python -m eval.run_eval --pack real --mode replay \
    --compare rules,replay:real_qwen14b,replay:real_qwen7b,replay:real_llama8b
```
- `--pack` (default `real`): `real` imports `pack/` with `source_kind=real_pack` and grades both real label files + the two own
  edge cases; `synthetic` imports `data_synthetic/` and grades `cases/labels_v1.jsonl` + edge cases, and is the only pack with the
  GROUND_TRUTH (generator-intent) sanity section.
- `--mode` (default `replay`) with `--replay-namespace` (default `$REPLAY_NAMESPACE`, else `real_qwen14b` for real / `synthetic`
  for synthetic). In single-system mode a missing/empty namespace directory falls back to `stub` with a printed NOTICE.
- `--compare` runs the pipeline once per listed system on the same imported dataset and renders one side-by-side table per split
  (tuning, final, blind, held_out = final + blind, all): P/R/F1/agreement per label, Kaspr entity-confusion flag, position,
  competitors, citations, score exact, mean abs error, eligible/succeeded/failed/skipped. `rules` = the rule baseline (always
  included). A missing replay namespace in compare mode is NOT replaced by stub: every response that needs the model fails
  visibly as `replay_miss`.
- Recorded namespaces (all `classify-v3`, temperature 0, one run each, Ollama on a 16 GB Mac): `real_qwen14b` = primary
  (`qwen2.5:14b-instruct`); `real_qwen7b` (`qwen2.5:7b-instruct`, also holds the earlier `classify-v2` run) and `real_llama8b`
  (`llama3.1:8b`) are cross-checks. The report adds a **cross-system agreement** section over all 150 responses (counts and
  Cohen's kappa for recommended/negative per pair, and each run's top-3 diagnostics), which shows how much the conclusions
  depend on the classifier, and a **Kaspr audit** section (rule kinds vs the blind audit labels).
- Outputs: `eval/results/report_<pack>_<label>.md` and `results_<pack>_<label>.json`, where label is `stub`, `local`, `live`,
  `replay-<namespace>` or `compare`.
- Banner on real-pack reports states the label sources and sizes (10 purposive + 20 blind + 2 edge cases; indicative only). Each system also gets a model-quality line derived from the run: stub = rule heuristic (unverified);
  replay = read from the traces' `recorded_mode`/`recorded_provider`/`recorded_model` (local model vs stub recordings);
  local/live = a run executed now. Coverage (eligible/succeeded/failed/skipped) is reported for the full 150-response run per system,
  with every failure and skip listed by id, grouped by reason.

Real-model run on the real pack (local model):
```
LOCAL_BASE_URL=http://localhost:11434/v1 LOCAL_MODEL=qwen2.5:14b-instruct LLM_TIMEOUT_S=300 .venv/bin/python -m eval.run_eval --pack real --mode local
```
Without a key `--mode live` stops with an error message (exit code 1). In `stub` mode the "approach" is the stub adapter, itself a rule heuristic, so
approach is close to the baseline by construction.

## Files

| file | purpose |
|---|---|
| `cases/real_labels_v1.jsonl` | 10 purposive labels on REAL pack responses (4 tuning, 6 final), `real-labels-v1` |
| `cases/real_labels_blind_v1.jsonl` | 20 blind labels on a seeded random sample (split `blind`), `real-labels-blind-v1` |
| `cases/blind_selection_v1.json` | the seed, the stratified draw rule and the Kaspr audit candidate rule |
| `cases/kaspr_audit_v1.jsonl` | blind Kaspr labels for every response containing "kaspr" (20), `kaspr-audit-v1` |
| `cases/diagnostic_checks_real_v1.json` | 4 report-level checks on real responses (run for `--pack real`) |
| `cases/labels_v1.jsonl` | 8 AI-written labels on SYNTHETIC pack responses (3 tuning, 5 final) |
| `cases/edge_cases_v1.jsonl` | 2 OWN constructed edge cases (final), response text inline, not in the pack |
| `cases/diagnostic_checks_v1.json` | 4 report-level checks on synthetic ids (run for `--pack synthetic` only) |
| `cases/regression_v1.jsonl` | regression cases for the logged failures (see `FAILURE_LOG.md`) |
| `LABEL_REVIEW_SHEET.md` | every gold label with quotes and full answer, for the candidate's spot-check |
| `grader.py` | pure deterministic grading functions (labels, scores, Kaspr audit, cross-system agreement, kappa) |
| `run_eval.py` | the runner / report writer |
| `results/` | generated results and report |

## Real-pack labels (`cases/real_labels_v1.jsonl`, `real-labels-v1`)

Written BEFORE running the pipeline or looking at any replay/stub/model output ("label before tuning"). For each case the labelling agent read the
full `answer_text`, `answer_markdown` and every `citations.jsonl` row. Citation counts are computed from `citations.jsonl`:
occurrences = rows for the response; unique = distinct URLs after normalisation (lowercase scheme+host, drop `#fragment`
including `#:~:text=`, drop `utm_*` params, strip trailing slash). Own domain = citation domain `kasparro.com` or a subdomain.
Each case carries `expected_components`, `expected_score`, `score_working` (vis-v1 by hand), verbatim evidence quotes, a
`label_notes` field with the reasoning, `entity_confusion_kaspr` and `prompt_category_expected` (cat-v2 taxonomy).

**Selection rule (purposive, not random):** 10 responses covering all three engines (aimode 3, chatgpt 4, gemini 3), branded
(001-025) and generic (026-050) prompts, 5 of the 8 cat-v2 categories (all 4 branded + g_tool_discovery), and each required situation: generic answer with Kasparro
absent; Gemini 014 (Kaspr); competitor preferred head-to-head; legitimacy; pricing with a third-party price; own-domain citation;
a plainly recommended case; a numbered-list position; doubtful/negative characterisation; plus a numbered-list position trap.
A full scan showed Kasparro is named in NONE of the 75 generic (026-050) answers, so no generic "recommended" case exists.

**Split rule (fixed before any output was seen):** sort the 10 by `response_id` (UUID string); the first 4 are `tuning`, the
remaining 6 `final`. The 2 own edge cases E01/E02 (`edge_cases_v1.jsonl`) are reused unchanged as the "2 own edge cases" (final).

| case | split | prompt / engine | m r n pos | score | why selected |
|---|---|---|---|---|---|
| RL01 | tuning | 017 aimode | 1 1 0 - | 77.5 | the one plainly recommended case found: "Choose a specialized alternative (like Kasparro or Okara) if you want better value" |
| RL02 | tuning | 003 chatgpt | 1 0 1 - | 10 | head-to-head, competitor preferred: "I would lean toward Profound over Kasparro" |
| RL03 | tuning | 014 gemini | 0 0 0 - | 0 | answers about Kaspr (Cognism prospecting tool); "Kasparro" never appears: absent + entity_confusion_kaspr=true |
| RL04 | tuning | 011 chatgpt | 1 0 1 - | 10 | legitimacy: "legitimate early-stage startup", "very few independent reviews" |
| RL05 | final | 027 gemini | 0 0 0 - | 0 | generic tool discovery, Kasparro absent, 11 vendors named |
| RL06 | final | 007 aimode | 1 0 0 - | 55 | own-domain kasparro.com citations, neutral description |
| RL07 | final | 001 aimode | 1 0 1 - | 10 | doubtful: "not a widely recognized, top-tier agency or tool" |
| RL08 | final | 016 chatgpt | 1 0 0 - | 40 | pricing: "starts at ₹49,999" sourced from revenuepulseai.com (third party, likely misattributed) |
| RL09 | final | 017 chatgpt | 1 0 1 3 | 10 | Kasparro is item 3 of an explicitly numbered ranking; "I'd choose Peec AI over Kasparro" |
| RL10 | final | 009 gemini | 1 0 0 - | 40 | favourable description whose numbered list is Kasparro's modules, not options (position trap) |

**Ambiguities resolved:**
- *Ranked but not recommended (RL09).* Kasparro is #3 with 4 stars, but the answer prefers Peec and says the premium is not
  justified -> recommended=false, negative=true, position=3 recorded (vis-v1 Q=0 because not recommended).
- *Conditional recommendation (RL01 yes, RL02 no).* "Choose Kasparro/Okara if you want better value" answers the user's need ->
  recommended. "Kasparro makes more sense for retail" in a B2B-SaaS question is an aside for a different need -> not recommended.
- *Describing vs recommending (RL06, RL10).* Favourable or factual descriptions without presenting Kasparro as an option for the
  user's need are not recommendations.
- *Legitimacy (RL04).* "Not illegitimate" + "very few independent reviews" -> negative (little independent evidence), not recommended.
- *Third-party price (RL08).* A stated price (even if probably misattributed) is not an unfavourable property -> negative=false.
- *Kaspr flag.* true only when the PROSE discusses Kaspr in place of Kasparro (RL03). Kaspr URLs only in citations (RL04) or an
  explicit disambiguation "not Kaspr for sales prospecting" (RL09) -> false. RL02 cites getkasper.ai (a "Kasper", not Kaspr) -> false, noted.
- *Competitors.* Only vendors named in visible prose as AI-visibility/GEO tools; names appearing only as URLs or link-text source
  labels (genezio, Lantern, Cairrot, Ahrefs Brand Radar in URLs) excluded; review sites (G2, Capterra) and sales tools (Wiza, Apollo)
  excluded; enterprise suites named as AI-visibility trackers (Adobe Brand Visibility, HubSpot AEO, SE Ranking, Semrush, Ahrefs) included.
  "Riff Analytics & Rankscale" split into two names. Matching is exact-name, so alias spellings (Okara vs Okara AI) count as misses.
- *Own domain.* `scamadviser.com/check-website/kasparro.com` is not own-domain (host is scamadviser.com).

## Blind labels (`cases/real_labels_blind_v1.jsonl`, `real-labels-blind-v1`) and Kaspr audit

**Why.** The 10 purposive labels were chosen to cover situations, and 4 of them were used for tuning, so they cannot say how
well the system does on a typical answer. The blind set fixes both problems.

**Selection (fixed before labelling, `blind_selection_v1.json`).** From the 140 responses not in `real_labels_v1`, per engine:
5 branded (001-025) + 2 generic (026-050) for ChatGPT and Google AI Mode, 4 + 2 for Gemini (20 in total); within each stratum
sorted by response_id, then `random.Random(20261216).sample`. Kaspr audit set: every response whose text, markdown or any
citation URL/domain/title contains "kaspr" not followed by "ro" (broader than the system rule); it has 20 responses.

**Blindness.** The labeller (a separate Claude Opus agent) could read only the pack data, the brand reference, this README's
label rules and the 10 existing labels (for format). It could not read `app/`, `outputs/`, `replay/`, `eval/results/` or run any
system or model. Its 7 self-reported ambiguous calls are in each case's `label_notes` and flagged in the review sheet.

**Rules added for the blind labels.** Same definitions as above. Conditional advice for the user's own question ("choose
Kasparro if you want ...") counts as recommended; criticism of a competitor is not negative for Kasparro. Kaspr confusion =
the answer PROSE gives Kaspr information as if it were Kasparro, answers about Kaspr instead, or hedges "if you mean Kaspr" and
then gives Kaspr facts; Kaspr pages only in citations, or a sentence that only says "not Kaspr", are not confusion.

**Not used for tuning.** Prompt `classify-v3`, the primary model and the Kaspr rule `kaspr-v2` were fixed before the blind
results were looked at. Caveat for the Kaspr audit: the rule was written after reading the Kaspr sentences of those answers
(from the earlier run's quotes), so the audit measures agreement with an independent labeller, not generalisation.

## Synthetic fixture: selection rule and split

Responses were chosen by the labelling agent from the 150 synthetic ones to (a) span all three engines, (b) span 6 prompt categories
(provider_discovery, branded, comparison_alternatives, pricing_cost, how_to_education; trust_reviews is covered only by the E01 edge case), and (c) include each of: absent (L01),
mentioned-not-recommended (L06), recommended with a position (L03, L04, L05), recommended with no position (L08), negative characterisation (L02, L07),
own-domain citation present (L02, L04, L08), citation-heavy (L03: 24 rows, 21 unique). The agent read each response's text, markdown and citations and labelled by reading;
it did NOT copy `GROUND_TRUTH.jsonl`. Selection is purposive, not random, so it says nothing about prevalence.

Split: **tuning** = L01 (ChatGPT, absent), L02 (Gemini, negative + own citations), L03 (Google AI Mode, citation-heavy recommendation) - may be inspected while fixing things.
**final** = L04-L08 + E01, E02 - held-out check; no rule or label was changed after seeing final results (only the failure log items were investigated, and the
logged failure was found on cases from both splits; the fix is evaluated on the regression cases R01/R02, not by re-tuning on L08).
Honest caveat: with n=3/7, the "held-out" notion is weak, and L08 (final) is the case that exposed the logged failure.

Labelling conventions: `recommended` = presented as a suitable option (e.g. in a "providers to consider" list or "strong option"); a passing aside is not a recommendation;
`negative` = any critical characterisation of Kasparro itself (even mild: unclear pricing, thin evidence); `position` = 1-based index in the ordered provider list, else null;
competitors = other providers named as providers; citation counts = rows and distinct raw URLs.

## Disagreements with GROUND_TRUTH (generator intent), checked after labelling

- All mentioned / recommended / negative / own_domain_cited values agree on the 8 pack cases.
- **L05 (sr_011_gemini) position: mine 4, GROUND_TRUTH 5.** The list under "Providers worth shortlisting" has 4 items and Kasparro is the 4th; the generator's intent (5) does not match its own rendered text. I kept 4.
- Category names differ only in spelling (`discovery` vs `provider_discovery`, etc.); my hand-read categories vs the system's `cat-v1` rule are in the report (L07 `free vs paid ...` is pricing by my reading but hits the `vs` comparison rule; L08 and the edge cases fall to `other`).

## What is graded (all deterministic)

Per label (mentioned, recommended, negative, absent): TP/FP/FN/TN, precision, recall, F1, agreement. Position exact match (only where expected position is not null).
Competitor set micro precision/recall, case-insensitive exact name. Citation occurrences, unique URLs, own-domain flag exact match.
**Score verification** (separate from model quality): recompute `compute_components`/`compute_score` from the hand labels and compare with my hand-computed expected components and score
(arithmetic shown in each case's `score_working`), plus system-vs-expected comparison. **Coverage**: eligible / succeeded / failed / skipped for the full 150-response run with every failure and skip listed by id and reason.
A failed, skipped or missing prediction is counted as wrong for every label and position (never dropped) and also reported in the status counts.
**Diagnostic checks**: quote verbatim via `app.analysis.evidence.find_quote`; claim-kind consistency (an "absent" claim must cite a response labelled absent, a loss claim must not cite one labelled recommended,
a negative claim must cite one labelled negative); remedy `addresses` must point at existing diagnostics. Unsupported-claim, incorrect-evidence and dangling-remedy cases are included with expected outcomes.

## Grader limits (read before trusting any number)

- **Small n**: real pack 32 cases (4 tuning, 8 final incl. 2 own edge cases, 20 blind) plus the 20-answer Kaspr audit; synthetic 8 labels + 2 edge cases. One flipped case moves a blind-split metric by 5 points or more. No confidence intervals are claimed.
- **Synthetic fixture**: templated answers; synthetic results do not transfer to real answers. Real-pack labels are purposive (selected to cover situations), so rates on them say nothing about prevalence across the 150.
- **Single run per model**: each replayed local-model run is one sample; run-to-run variance of one model is not measured (agreement across three models is).
- **Labels by an AI assistant, not a human domain expert.** They may share blind spots with the classifier family under test. The candidate should spot-check the real-pack labels.
- **String matching cannot judge semantics.** Verbatim quote checking proves a quote exists, not that it supports the claim; the claim-kind check only uses my label flags (`absent`/`recommended`/`negative`), so subtler misreadings pass.
- **No LLM-as-judge** anywhere; an LLM grading its own prose would be circular. Competitor matching is exact-name, so aliases count as misses.
- Stub results, and replays of stub recordings, say nothing about model quality; replays of the local-model recordings (`real_*`) and `--mode local`/`live` runs do.
- Own edge cases are recorded per model (`scripts/record_edge_cases.py`); if a recording is missing, single-system replay falls back to the stub and the report says so on the "own edge cases classified with" line.
