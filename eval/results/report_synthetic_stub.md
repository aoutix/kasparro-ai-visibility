# Evaluation report: SYNTHETIC stand-in pack (data_synthetic/) (stub)

> **MODEL QUALITY UNVERIFIED (replay/stub, synthetic data)**
> Labels were written by an AI assistant on SYNTHETIC responses; this is not a result about Kasparro and not a human-expert evaluation.

## Systems and model-quality status

- **rules (baseline)**: deterministic rule baseline (`rules.rule_classify`); no model involved
- **stub**: stub adapter = a rule heuristic, NOT a model: MODEL QUALITY UNVERIFIED (exercises the pipeline mechanics only)
  - run `run_6d3dd8816912` status `completed`; provider `stub`, model `stub-rules-v1`
  - own edge cases classified with: `stub`

- versions: classifier_prompt=`classify-v3`, synthesis_prompt=`synthesize-v1`, scoring=`vis-v1`, category=`cat-v2`, labels=`labels-v1`, edge_cases=`labels-v1 (E01/E02, own constructed)`, diagnostic_checks=`diag-checks-v1`
- real-model command (local model): `LOCAL_BASE_URL=http://localhost:11434/v1 LOCAL_MODEL=qwen2.5:14b-instruct LLM_TIMEOUT_S=300 .venv/bin/python -m eval.run_eval --pack real --mode local`

## Split: tuning (n=3)

Baseline = rule classifier; other columns = the application pipeline with the named adapter. Same cases. Failed/skipped/missing predictions count as WRONG (never dropped). Tuning cases may be inspected while fixing prompts and rules.

| metric | rules (baseline) | stub (pipeline) |
|---|---|---|
| mentioned | P=1.00 R=1.00 F1=1.00 agree=3/3 | P=1.00 R=1.00 F1=1.00 agree=3/3 |
| recommended | P=1.00 R=1.00 F1=1.00 agree=3/3 | P=1.00 R=1.00 F1=1.00 agree=3/3 |
| negative | P=n/a R=0.00 F1=n/a agree=2/3 | P=n/a R=0.00 F1=n/a agree=2/3 |
| absent | P=1.00 R=1.00 F1=1.00 agree=3/3 | P=1.00 R=1.00 F1=1.00 agree=3/3 |
| entity confusion (Kaspr) flag | n/a | n/a |
| position exact (expected non-null) | 1/1 | 1/1 |
| position given where gold has none | 0 | 0 |
| competitors (micro) | P=1.00 R=1.00 | P=1.00 R=1.00 |
| citation occurrences / unique / own-domain exact | 3/3/3 of 3 | 3/3/3 of 3 |
| system components match expected | 2/3 | 2/3 |
| system score matches expected (exact) | 2/3 | 2/3 |
| mean abs score error | 10.00 | 10.00 |
| status eligible/succ/failed/skipped | 3/3/0/0 | 3/3/0/0 |

## Split: final (n=7)

Baseline = rule classifier; other columns = the application pipeline with the named adapter. Same cases. Failed/skipped/missing predictions count as WRONG (never dropped). Purposive held-out cases. Caveat: RL09 (final) informed the kaspr-v2 rule, so the Kaspr flag on this split is not held-out.

| metric | rules (baseline) | stub (pipeline) |
|---|---|---|
| mentioned | P=1.00 R=1.00 F1=1.00 agree=7/7 | P=1.00 R=1.00 F1=1.00 agree=7/7 |
| recommended | P=1.00 R=1.00 F1=1.00 agree=7/7 | P=1.00 R=1.00 F1=1.00 agree=7/7 |
| negative | P=1.00 R=1.00 F1=1.00 agree=7/7 | P=1.00 R=1.00 F1=1.00 agree=7/7 |
| absent | P=n/a R=n/a F1=n/a agree=7/7 | P=n/a R=n/a F1=n/a agree=7/7 |
| entity confusion (Kaspr) flag | n/a | n/a |
| position exact (expected non-null) | 2/2 | 2/2 |
| position given where gold has none | 0 | 0 |
| competitors (micro) | P=1.00 R=0.91 | P=1.00 R=0.91 |
| citation occurrences / unique / own-domain exact | 7/7/7 of 7 | 7/7/7 of 7 |
| system components match expected | 7/7 | 7/7 |
| system score matches expected (exact) | 7/7 | 7/7 |
| mean abs score error | 0.00 | 0.00 |
| status eligible/succ/failed/skipped | 7/7/0/0 | 7/7/0/0 |

## Split: all (n=10)

Baseline = rule classifier; other columns = the application pipeline with the named adapter. Same cases. Failed/skipped/missing predictions count as WRONG (never dropped).

| metric | rules (baseline) | stub (pipeline) |
|---|---|---|
| mentioned | P=1.00 R=1.00 F1=1.00 agree=10/10 | P=1.00 R=1.00 F1=1.00 agree=10/10 |
| recommended | P=1.00 R=1.00 F1=1.00 agree=10/10 | P=1.00 R=1.00 F1=1.00 agree=10/10 |
| negative | P=1.00 R=0.67 F1=0.80 agree=9/10 | P=1.00 R=0.67 F1=0.80 agree=9/10 |
| absent | P=1.00 R=1.00 F1=1.00 agree=10/10 | P=1.00 R=1.00 F1=1.00 agree=10/10 |
| entity confusion (Kaspr) flag | n/a | n/a |
| position exact (expected non-null) | 3/3 | 3/3 |
| position given where gold has none | 0 | 0 |
| competitors (micro) | P=1.00 R=0.94 | P=1.00 R=0.94 |
| citation occurrences / unique / own-domain exact | 10/10/10 of 10 | 10/10/10 of 10 |
| system components match expected | 9/10 | 9/10 |
| system score matches expected (exact) | 9/10 | 9/10 |
| mean abs score error | 3.00 | 3.00 |
| status eligible/succ/failed/skipped | 10/10/0/0 | 10/10/0/0 |

## Per-case outcomes (mentioned/recommended/negative, position, score)

| case | split | expected | rules (baseline) | stub (pipeline) |
|---|---|---|---|---|
| L01 | tuning | 000 pos=None score=0 | 000 pos=None score=0.0 | 000 pos=None score=0.0 |
| L02 | tuning | 101 pos=None score=25.0 | 100 pos=None score=55.0 | 100 pos=None score=55.0 |
| L03 | tuning | 110 pos=4 score=73.75 | 110 pos=4 score=73.75 | 110 pos=4 score=73.75 |
| L04 | final | 110 pos=1 score=100 | 110 pos=1 score=100.0 | 110 pos=1 score=100.0 |
| L05 | final | 110 pos=4 score=73.75 | 110 pos=4 score=73.75 | 110 pos=4 score=73.75 |
| L06 | final | 100 pos=None score=40.0 | 100 pos=None score=40.0 | 100 pos=None score=40.0 |
| L07 | final | 101 pos=None score=10.0 | 101 pos=None score=10.0 | 101 pos=None score=10.0 |
| L08 | final | 110 pos=None score=92.5 | 110 pos=None score=92.5 | 110 pos=None score=92.5 |
| E01 | final | 101 pos=None score=10.0 | 101 pos=None score=10.0 | 101 pos=None score=10.0 |
| E02 | final | 100 pos=None score=55.0 | 100 pos=None score=55.0 | 100 pos=None score=55.0 |

Prompt category (stub, system `cat-v2` vs hand-read; plain string comparison): 2/10 agree. Mismatches: L01 expected provider_discovery got g_tool_discovery, L02 expected branded got b_fit_capability, L03 expected comparison_alternatives got g_tool_discovery, L04 expected provider_discovery got g_tool_discovery, L05 expected provider_discovery got g_tool_discovery, L06 expected comparison_alternatives got g_tool_discovery, L07 expected pricing_cost got g_tool_discovery, L08 expected how_to_education got g_other

## Deterministic score verification (vis-v1)

Recomputing `compute_components` + `compute_score` from the HAND labels reproduces the hand-computed expected values: score 10/10, components 10/10.

| case | expected | recomputed | ok |
|---|---|---|---|
| L01 | 0 | 0.0 | True |
| L02 | 25.0 | 25.0 | True |
| L03 | 73.75 | 73.75 | True |
| L04 | 100 | 100.0 | True |
| L05 | 73.75 | 73.75 | True |
| L06 | 40.0 | 40.0 | True |
| L07 | 10.0 | 10.0 | True |
| L08 | 92.5 | 92.5 | True |
| E01 | 10.0 | 10.0 | True |
| E02 | 55.0 | 55.0 | True |

## Coverage: stub (full synthetic pack run)

eligible=150 succeeded=149 failed=0 skipped=1 (pipeline counts: `{'eligible': 150, 'failed': 0, 'skipped': 1, 'succeeded': 149}`)

Failures (never dropped): none

Skipped:
- `empty_answer` x1: sr_002_gemini


## Diagnostic / remedy checks (`diag-checks-v1`; grader outcome == expected: 4/4)

| check | expected | grader got | as expected |
|---|---|---|---|
| DC1_correct | pass=True [] | pass=True [] | True |
| DC2_unsupported_claim | pass=False ['quote_not_found'] | pass=False ['quote_not_found'] | True |
| DC3_incorrect_evidence | pass=False ['claim_contradicted_by_labels'] | pass=False ['claim_contradicted_by_labels'] | True |
| DC4_dangling_remedy | pass=False ['unknown_diagnostic'] | pass=False ['unknown_diagnostic'] | True |

## Regression cases

| case | system | pass | note |
|---|---|---|---|
| R02 | rules (baseline) | True | REGRESSION for the synthetic-fixture failure (FAILURE_LOG, last section; pack case, same response as L08): recommended in prose but NOT in a ranked list; the nu |
| R02 | stub (pipeline) | True | REGRESSION for the synthetic-fixture failure (FAILURE_LOG, last section; pack case, same response as L08): recommended in prose but NOT in a ranked list; the nu |
| R01 | rules (baseline) | True | REGRESSION for the synthetic-fixture failure (FAILURE_LOG, last section): a numbered 'Sources' list whose first item is a Kasparro link was parsed as a ranked r |
| R01 | stub (pipeline) | True | REGRESSION for the synthetic-fixture failure (FAILURE_LOG, last section): a numbered 'Sources' list whose first item is a Kasparro link was parsed as a ranked r |

## Cross-system agreement on the full pack (all 150 responses, no gold labels)

How much the conclusions depend on which classifier is used. Counts are over responses each system analysed successfully; pairwise agreement uses responses where Kasparro is mentioned and both systems succeeded.

| system | succeeded | mentioned | recommended | negative | position given |
|---|---|---|---|---|---|
| rules (baseline) | 150 | 79 | 44 | 7 | 0 |
| stub | 149 | 79 | 43 | 7 | 15 |

| pair | n | recommended agree | recommended kappa | negative agree | negative kappa |
|---|---|---|---|---|---|
| rules (baseline) vs stub | 79 | 78/79 | 0.97 | 79/79 | 1.00 |

Top-3 diagnostics each system's run produces (same deterministic ranking):

- **stub**: D1 (loss) Kasparro is absent from unbranded discovery answers (55/125 mention it); D2 (win) kasparro.com is cited in some answers that mention Kasparro; D3 (loss) Lower mention rate in Gemini than Google AI Mode on non-branded prompts

## Secondary sanity check vs GROUND_TRUTH (all 150) - GENERATOR INTENT, NOT HUMAN LABELS

Failed/skipped responses count as wrong. Do not treat as accuracy.

| metric | rules (baseline) | stub (pipeline) |
|---|---|---|
| mentioned | P=0.99 R=1.00 F1=0.99 agree=149/150 | P=0.99 R=1.00 F1=0.99 agree=149/150 |
| recommended | P=0.96 R=1.00 F1=0.98 agree=148/150 | P=0.98 R=1.00 F1=0.99 agree=149/150 |
| negative | P=0.88 R=0.64 F1=0.74 agree=145/150 | P=0.88 R=0.64 F1=0.74 agree=145/150 |
| absent | P=1.00 R=0.99 F1=0.99 agree=149/150 | P=1.00 R=0.99 F1=0.99 agree=149/150 |
| entity confusion (Kaspr) flag | n/a | n/a |
| position exact (expected non-null) | 13/15 | 13/15 |
| position given where gold has none | 0 | 0 |
| competitors (micro) | P=1.00 R=1.00 | P=1.00 R=1.00 |
| citation occurrences / unique / own-domain exact | 149/149/149 of 150 | 149/149/149 of 150 |
| system components match expected | 142/150 | 143/150 |
| system score matches expected (exact) | 142/150 | 143/150 |
| mean abs score error | 1.06 | 0.81 |
| status eligible/succ/failed/skipped | 150/149/0/1 | 150/149/0/1 |

## Grader limits

See eval/README.md: small n (10 purposive + 20 blind + 2 edge cases), AI-written labels, exact string/set matching only, no LLM-as-judge; each model was recorded once, so run-to-run variance of one model is not measured (cross-model agreement is).
