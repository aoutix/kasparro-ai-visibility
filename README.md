# Kasparro AI-visibility analysis service

[![CI](https://github.com/aoutix/kasparro-ai-visibility/actions/workflows/ci.yml/badge.svg)](https://github.com/aoutix/kasparro-ai-visibility/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115-009688.svg)](https://fastapi.tiangolo.com/)
[![Tests](https://img.shields.io/badge/tests-239-brightgreen.svg)](tests/)
[![License: MIT](https://img.shields.io/badge/license-MIT-yellow.svg)](LICENSE)

A small backend that turns 50 prompts and 150 archived AI-assistant answers (ChatGPT, Gemini, Google AI Mode; captured
31 Jul 2026) into transparent brand-visibility scores, three evidence-backed diagnostics and three prioritised remedies.
An analyst edits the report, a reviewer approves or rejects it, and **the backend decides which version may be
exported** — not the client.

The interesting part is not the scoring. It is everything built so a number can be trusted: a deterministic rules
baseline the model cannot overrule, verbatim-evidence validation, denominators and 95% intervals on every rate, failed
responses counted rather than hidden, four interchangeable execution modes including a byte-exact replay of a recorded
local-model run, a measured evaluation against blind labels, and an approval that lapses when the method version
changes.

> **About this repository.** This is the engineering work for a take-home assignment, published as a code sample.
> The supplied input pack and everything that reproduces it in bulk — `pack/`, `outputs/real/`, `replay/real_*` and the
> real label files — are git-ignored by design and are **not** in this repository; they shipped only in the private
> submission archive. Everything needed to run, test and evaluate the service end to end on the included synthetic
> fixture is here, and the full method, findings and limits are written up in [`docs/`](docs/) and [`eval/`](eval/).

---

## Contents

- [What it does](#what-it-does)
- [Quickstart](#quickstart)
- [Run, test, evaluate](#run-test-evaluate)
- [Review console](#review-console)
- [API](#api)
- [Example requests](#example-requests)
- [How a score is made](#how-a-score-is-made)
- [Model access and execution modes](#model-access-and-execution-modes)
- [Testing and evaluation](#testing-and-evaluation)
- [Layout](#layout)
- [Design decisions](#design-decisions)
- [Limits](#limits)
- [Documentation](#documentation)
- [License](#license)

## What it does

```
pack (prompts, answers, citations)
        │
        ▼  POST /datasets        validate · field-map (map-v2) · duplicate policy · reject per record, never per payload
   dataset ──────────────────────────────────────────────────────────────────────────────────────────────────
        │
        ▼  POST /analyses        per answer: deterministic mention rules  →  LLM labels + verbatim evidence
   analysis run                 →  score (vis-v1)  →  aggregates with Wilson intervals  →  diagnostics + remedies
        │
        ▼  POST /reports         draft v1
   report ──► PATCH (If-Match) ──► submit (gate: 3 diagnostics, 3 remedies, every quote verbatim)
        │                              │
        │                              ▼  POST /decision   reviewer approves or rejects
        └──────────────────────────► GET /export           200 only if the latest version is approved,
                                                           the approval is current, and the stored hash re-verifies
```

Each stage records what produced it: execution mode, model, classifier-prompt version, scoring version and category
version travel with every response result, run, report version and export.

**What the analysis found** (on the supplied snapshot, written for a marketing lead in
[`docs/ANALYST_NOTES_REAL.md`](docs/ANALYST_NOTES_REAL.md)): the brand is named in 71 of 74 analysed branded answers and
in **0 of 75** generic category answers on every engine — the gap is discovery, not description; 18 of the 71 answers
that mention it add doubt, 13 of those on one engine; and 9 answers describe a different product with a similar name.
Three diagnostics, three remedies and the confidence behind each are in the notes and the
[decision note](docs/DECISION_NOTE.md).

## Quickstart

About two minutes. Python 3.10+ (tested on 3.11, macOS and Linux). No build step, no services, no model download.

```bash
git clone https://github.com/aoutix/kasparro-ai-visibility.git
cd kasparro-ai-visibility

python3.11 -m venv .venv
.venv/bin/pip install -r requirements.txt       # pinned; full freeze in requirements.lock.txt
cp .env.example .env                            # local demo tokens; set your own for anything shared
.venv/bin/python -m scripts.init_db             # SQLite schema (the server also applies it on startup)

.venv/bin/uvicorn app.main:app --port 8000      # console: http://127.0.0.1:8000/   API docs: /docs
```

In a second terminal, walk the entire review workflow against the running server:

```bash
PACK=data_synthetic bash scripts/demo_flow.sh   # 23 steps, including every denial
```

The server refuses to start with the public placeholder tokens unless `ALLOW_DEV_TOKENS=true` (set in `.env.example`
for a local demo; `/health` reports `dev_tokens: true` while they are in use).

If you hold the supplied pack, extract it to `./pack` (so that `pack/data/responses.jsonl` exists) and the same
commands run against it in replay mode; `(cd pack && python3 tools/check_pack.py)` checks its integrity. Without the
pack, everything runs on the controlled synthetic fixture in `data_synthetic/`, whose records carry
`"synthetic": true` and whose reports carry a warning, so the two can never be confused.

## Run, test, evaluate

```bash
.venv/bin/pytest -q                                              # 239 tests, ~3 s
.venv/bin/python -m eval.run_eval --pack synthetic --mode stub   # -> eval/results/report_synthetic_stub.md
bash scripts/demo_flow.sh                                        # uses ./pack when present, else the fixture
```

With the supplied pack present:

```bash
.venv/bin/python -m eval.run_eval --pack real --mode replay \
    --compare rules,replay:real_qwen14b,replay:real_qwen7b,replay:real_llama8b   # cross-model agreement table
REPLAY_NAMESPACE=real_qwen14b .venv/bin/python -m scripts.produce_outputs --pack pack --source-kind real_pack \
    --mode replay --out outputs/real --analyst-notes docs/ANALYST_NOTES_REAL.md  # regenerates outputs/real via the API
.venv/bin/python -m scripts.make_review_sheet                                    # every gold label + full answer
```

`demo_flow.sh` covers import → analyse → create report → wrong-role, missing-token, missing `If-Match` (428) and stale
`If-Match` (412) denials → submit → reviewer rejects → **export blocked (409)** → edit creates v2 → submit → approve →
export 200 → **edit after approval creates v3, export of latest blocked** → explicit export of the approved v2,
labelled `superseded_by: 3`.

## Review console

`http://127.0.0.1:8000/` serves a small browser client of the same API (plain HTML/CSS/JS in
[`app/static/`](app/static/), no build step). It shows scores and coverage with denominators and 95% intervals by
engine and prompt category, every response with its evidence highlighted in the archived answer, and the review
workflow: edit → submit → approve/reject → export, with the version history and decisions.

It holds no authority of its own: you paste the analyst or reviewer token, the role comes from the server
(`GET /me`), and every action is the documented request, so the backend still enforces roles, `If-Match` and the
export rules. Read-only endpoints it uses: `GET /me`, `/datasets`, `/analyses`, `/reports`, `/responses/{id}`.

## API

Interactive OpenAPI docs at `/docs`. Identity comes only from the bearer token; `analyst` may import, analyse and
author, `reviewer` may decide, both may read.

| Method | Path | Role | Notes |
|---|---|---|---|
| `GET` | `/health` | — | mode, versions, `dev_tokens` |
| `GET` | `/me` | any | identity and role, from the token |
| `POST` | `/datasets` | analyst | 201; re-import of identical records returns `reused` |
| `GET` | `/datasets`, `/datasets/{id}` | any | counts and import errors |
| `POST` | `/analyses` | analyst | 201 in-request, or 202 with `{"background": true}` |
| `GET` | `/analyses/{run_id}` | any | status, counts, usage, versions, mode |
| `GET` | `/analyses/{run_id}/results` | any | per-response results; `?status=failed` to triage |
| `GET` | `/responses/{id}` | any | the archived answer, its citations and its result |
| `POST` | `/reports` | analyst | draft v1 built from a run |
| `GET` | `/reports/{id}`, `/reports/{id}/versions/{n}` | any | current version carries an `etag` |
| `PATCH` | `/reports/{id}` | analyst | needs `If-Match`: 428 if absent, 412 if stale |
| `POST` | `/reports/{id}/submit` | analyst | 422 unless 3 diagnostics, 3 remedies and verbatim evidence |
| `POST` | `/reports/{id}/decision` | reviewer | approve or reject a submitted version, comment required |
| `GET` | `/reports/{id}/export[?version=N]` | any | 200 only if approved, current and hash-verified |

Errors are always `{"error": {"code", "message", "details"}}` with a correct status — `409 not_approved`,
`409 approval_expired`, `409 approval_outdated`, `412`/`428` on locking, `422 incomplete_report`,
`422 unsupported_evidence`, `403 path_not_allowed`, `503` when a model is unavailable.

## Example requests

A `role` or `actor` field in a body is rejected (422). PATCH and submit need `If-Match` with the report's current
`etag` (from GET), so two analysts cannot overwrite each other.

```bash
A="Authorization: Bearer $ANALYST_TOKEN"; R="Authorization: Bearer $REVIEWER_TOKEN"; H=http://127.0.0.1:8000
curl -s -XPOST $H/datasets -H "$A" -H 'content-type: application/json' \
     -d '{"name":"kasparro-2026-07-31","source_kind":"real_pack","pack_path":"pack"}'       # 201; again -> all "reused"
curl -s -XPOST $H/analyses -H "$A" -H 'content-type: application/json' -d '{"dataset_id":"ds_…"}'           # 201, finished
curl -s -XPOST $H/analyses -H "$A" -H 'content-type: application/json' -d '{"dataset_id":"ds_…","background":true}'  # 202
curl -s $H/analyses/run_… -H "$A";  curl -s "$H/analyses/run_…/results?status=failed" -H "$A"
curl -s -XPOST $H/reports -H "$A" -H 'content-type: application/json' -d '{"analysis_run_id":"run_…"}'
ETAG=$(curl -s $H/reports/rep_… -H "$A" | python3 -c 'import json,sys;print(json.load(sys.stdin)["etag"])')
curl -s -XPATCH $H/reports/rep_… -H "$A" -H "If-Match: $ETAG" -H 'content-type: application/json' \
     -d '{"analyst_notes":"Checked D2 quotes."}'                                             # returns the new etag
curl -s -XPOST $H/reports/rep_…/submit -H "$A" -H "If-Match: <new etag>"   # 422 if < 3 diagnostics/remedies or a bad quote
curl -s -XPOST $H/reports/rep_…/decision -H "$R" -H 'content-type: application/json' \
     -d '{"version":1,"decision":"reject","comment":"D3 needs the Kaspr-only answers listed."}'
curl -s $H/reports/rep_…/export -H "$A"               # 409 unless the latest version is approved (and the approval current)
curl -s "$H/reports/rep_…/export?version=2" -H "$A"   # an older approved immutable version, labelled superseded_by
```

## How a score is made

Per answer, visibility is `clip(100 × (0.40·P + 0.30·R + 0.15·Q + 0.15·C) − 30·N, 0, 100)` (`vis-v1`), where P is a
deterministic brand mention, R a recommendation, Q a position term (`1/position`, or 0.5 when a recommendation gives no
position, flagged `position_unknown`), C a citation of the brand's own domain, and N negative sentiment.

The division of labour is deliberate:

- **Rules decide presence.** Mention detection is deterministic and excludes URL-only occurrences. If the model says
  "recommended" where no mention was detected, the label is set false and flagged `contradiction`.
- **The model decides judgement** — recommended, negative, position, competitors — and must return a verbatim quote for
  each. A quote not found character-for-character in the answer it names is dropped and flagged; a positive label with
  no surviving evidence becomes false, flagged `unsupported_label:<label>`.
- **Failures stay visible.** An empty answer is `skipped`; a timeout, provider error, malformed JSON or exhausted
  budget is `failed` with a reason, scored `NULL`, excluded from means, and always counted and listable.
- **Aggregates carry denominators.** Mention, recommendation, negative and own-citation rates each report numerator,
  denominator and a Wilson 95% interval, by engine, by category, by engine × category, and split branded vs generic,
  with same-prompt engine agreement and competitor counts beside them.

## Model access and execution modes

Every run, per-response trace, report and export carries its execution mode and, for replay, the model that was
recorded.

| `LLM_MODE` | What runs | Needs |
|---|---|---|
| `replay` (default) | Recorded model outputs from `replay/$REPLAY_NAMESPACE`. `real_qwen14b` (default) = the primary run on the real pack; `real_qwen7b`, `real_llama8b` = cross-check runs; `synthetic` = stub recording for tests (the only namespace in this repository). | nothing |
| `local` | Real model through any OpenAI-compatible server. Used here: Ollama, temperature 0, prompt `classify-v3`. | `brew install ollama && ollama serve && ollama pull qwen2.5:14b-instruct` (9 GB) |
| `stub` | Deterministic heuristic with fault injection (`STUB_FAULTS=id:timeout,id:malformed`), used by the engineering tests. | nothing |
| `live` | Anthropic Messages API adapter. Not used: the brief needs hiring-team approval for hosted models. Without a key it fails fast with 503. | an approved key |

Re-record the primary run: `LLM_MODE=local LOCAL_MODEL=qwen2.5:14b-instruct LLM_TIMEOUT_S=300 .venv/bin/python -m
scripts.record_replay --dataset-dir pack --mode local --namespace real_qwen14b --clean` (72 model calls, about
22 minutes on a 16 GB Mac; the other 78 answers do not name the brand and need no call), then
`python -m scripts.record_edge_cases --namespace real_qwen14b` for the two own edge cases. Each model was recorded
once, so run-to-run variance of one model is not measured; agreement between the three models is.

Calls are bounded on every axis — per-run call budget, timeout, retries, input characters and output tokens — so a
stuck provider cannot turn into an unbounded bill or a hung request.

## Testing and evaluation

`pytest -q` runs **239 tests**: ingest validation and the duplicate policy, auth and role denials, the full report
state machine, `If-Match` locking, approval expiry and staleness, the export gate, the scoring and aggregation maths,
evidence validation, the console's read paths, model-unavailable handling, and controlled failure fixtures
([`fixtures/`](fixtures/)) for an invalid pack, an all-invalid pack, a duplicate pack and a label mismatch. The tests
that need the git-ignored real pack skip without it, so a clean clone is green.

Tests say the code does what was intended; the evaluation says whether the intent was right.
[`eval/`](eval/) holds purposive and blind gold labels, edge and regression cases, a grader and a runner, and reports
how the classifier compared with the rules baseline and with three local models. On 20 blind-labelled answers the
classifier matched the gold score exactly in 17 and under-detects mild doubt (negative recall 0.60) — so the headline
doubt count is more likely an undercount than an overcount, and the notes say so. Every failure found during the build,
what it changed and the regression that pins it are in [`eval/FAILURE_LOG.md`](eval/FAILURE_LOG.md).

## Layout

```
app/config.py, contracts.py           env-only settings + token identities; versioned pydantic contracts
app/schema.sql, db.py                 SQLite schema and helpers
app/auth.py                           bearer-token identity; role from the token, never from the body
app/ingest.py (+ingest_mapping.json)  validation, field mapping (map-v2), duplicate policy (same id+hash reused,
                                      changed content rejected)
app/analysis/                         rules (mentions, baseline, Kaspr rule kaspr-v2), categories (cat-v2),
                                      domains (domains-v1), llm adapters, classify (prompts/classify_v3.txt),
                                      scoring (vis-v1), aggregate, diagnostics, pipeline
app/reports.py, main.py               report versions, submit gate, If-Match locking, approval expiry, export gate;
                                      FastAPI routes
app/static/                           review console (plain HTML/CSS/JS, no build step)
eval/                                 labels (purposive, blind, brand-confusion audit), edge/regression cases,
                                      grader, runner, results, FAILURE_LOG.md
docs/                                 decision note, analyst notes, accuracy check, pack verification, design, brief
fixtures/, data_synthetic/            controlled failure fixtures and a generated test pack (engineering tests only)
replay/                               recorded model outputs (synthetic here; real_* namespaces stay private)
scripts/                              demo, init_db, record_replay, record_edge_cases, produce_outputs,
                                      make_review_sheet, make_synthetic_pack, verify_pack
tests/                                239 tests across ingest, auth, reports, review safeguards, API and analysis
```

## Design decisions

Fuller reasoning in [`docs/DESIGN.md`](docs/DESIGN.md) and [`docs/DECISION_NOTE.md`](docs/DECISION_NOTE.md).

- **The client holds no authority.** Role is derived from which token is presented. Bodies are `extra="forbid"`, so a
  `role` or `actor` field is a 422, and the console cannot grant itself anything the API would not.
- **Approval is a fact about a version, not a flag.** Versions are immutable once submitted; editing an approved report
  creates a new draft and the old approved version stays exportable, labelled `superseded_by`. An approval lapses after
  30 days and whenever the classifier, scoring or category version changes — an export is only ever a number a person
  approved under a method that still holds.
- **Bad records do not sink good ones.** Per-record errors are collected and reported; valid records still import. Only
  a payload with zero valid responses fails as a whole, and then nothing is persisted.
- **Model output is untrusted data.** Answer text is delimited and labelled as data, and nothing a model returns can
  affect anything beyond that one response's labels.
- **Stable IDs are the primary keys.** Re-importing identical records links them to the new dataset rather than
  duplicating them; the same ID with changed content is rejected as a conflict.
- **SQLite and the standard library.** The data is 2,639 records. A queue, an ORM and a migration framework would be
  scaffolding around a problem this does not have — the limits of that choice are stated below rather than hidden.

## Limits

- `POST /analyses` runs in the request by default (under 1 s in replay). `"background": true` runs it in a worker
  thread and returns 202; a run interrupted by a restart is marked failed at startup. This is one process with a
  thread, not a queue: a production version needs a job table and separate workers.
- SQLite has one writer; concurrent report edits are serialised and checked with `If-Match`.
- An approval authorises export for 30 days (`APPROVAL_MAX_AGE_DAYS`) and lapses when the classifier, scoring or
  category version changes. The approval in `outputs/real` was made by `scripts/produce_outputs.py`, not by a person,
  and says so.
- One answer per prompt and engine: this is a snapshot of a single capture, not a ranking, and no run-to-run variance
  of a single model is measured.
- The accuracy check in [`docs/ACCURACY_CHECK.json`](docs/ACCURACY_CHECK.json) was made against dated references only;
  cited pages were not opened, so citation support remains unverified.

## Documentation

| Document | What it covers |
|---|---|
| [`docs/DECISION_NOTE.md`](docs/DECISION_NOTE.md) | The decisions that shaped the build and the reasoning behind them |
| [`docs/ANALYST_NOTES_REAL.md`](docs/ANALYST_NOTES_REAL.md) | The findings, written for a marketing lead, with how sure and what would change them |
| [`docs/DESIGN.md`](docs/DESIGN.md) | Module contracts, interfaces and the policies implemented |
| [`docs/ACCURACY_CHECK.json`](docs/ACCURACY_CHECK.json) | Material claims in the answers, checked against dated references |
| [`docs/ASSIGNMENT_BRIEF.md`](docs/ASSIGNMENT_BRIEF.md) | The brief this was built against |
| [`eval/README.md`](eval/README.md) | How the gold labels were made, and the blind split |
| [`eval/FAILURE_LOG.md`](eval/FAILURE_LOG.md) | Every failure found, its fix and the regression that pins it |
| [`CONTRIBUTING.md`](CONTRIBUTING.md) | Ground rules carried over from the build |

## License

[MIT](LICENSE). The supplied assignment pack and the brand data it contains are not covered by this license and are not
included in this repository.
