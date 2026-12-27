# Build design (leader contract for parallel work)

Project root: `/Users/adityadas/Projects/kasparro-ai-visibility`. Python 3.11 venv at `.venv/` (`.venv/bin/python`, `.venv/bin/pytest`).
Dependencies are FIXED to `requirements.txt` (fastapi, uvicorn, pydantic v2, httpx, pytest). Do not add packages; use the stdlib.

Assignment brief: `docs/ASSIGNMENT_BRIEF.md` (read it). Shared, already-written files — do not change their meaning without telling the leader:
`app/config.py`, `app/schema.sql`, `app/contracts.py`.

## Build history (internal design note)

This file was the contract the build agents worked from. The pack's subfolders were at first missed when listing the Drive
folder, so the ingestion layer was built against a guessed contract with a field-alias mapping (`app/ingest_mapping.json`)
and exercised on a generated fixture (`data_synthetic/`). Once the real pack was located, the mapping was verified (map-v2):
50/150/2,439 records import with 0 rejected, and all real results come from the real pack. The synthetic pack is now only
a controlled fixture for engineering tests; its records carry `"synthetic": true` and reports built from it carry a warning.

## Modules and owners

| Path | Owner | Purpose |
|---|---|---|
| `app/db.py` | A | `connect(path) -> sqlite3.Connection` (row_factory=Row, foreign_keys on, WAL off), `init_db(conn)` applies schema.sql idempotently, `now_iso()`, `new_id(prefix)`, `dumps(obj)` canonical JSON (sort_keys, separators), `sha256_json(obj)` |
| `app/auth.py` | A | FastAPI dependency: `Authorization: Bearer <token>` → `Identity` from `settings.tokens`; 401 missing/unknown; `require_role("analyst")` → 403 |
| `app/ingest.py` + `app/ingest_mapping.json` | A | load pack dir or inline payload → alias-map → validate with contracts → persist with duplicate policy |
| `app/reports.py` | A | report version state machine (pure functions on a connection) |
| `app/main.py` | A | FastAPI app, routes, structured errors, OpenAPI at /docs |
| `scripts/demo_flow.sh` | A | curl walk-through analyse > edit > submit > reject > edit > submit > approve > export, plus denials |
| `tests/test_api_*.py`, `tests/test_ingest.py`, `tests/test_reports.py` | A | backend tests |
| `app/analysis/*` | B | LLM adapters, rule baseline, classification, categories, scoring, aggregation, diagnostics, pipeline |
| `app/analysis/prompts/*.txt` | B | versioned model prompts |
| `scripts/record_replay.py` | B | run an adapter over a dataset and write replay files |
| `tests/test_analysis_*.py` | B | analysis unit tests |
| `scripts/make_synthetic_pack.py`, `data_synthetic/*`, `fixtures/*` | C | synthetic pack + controlled failure fixtures |
| `eval/*` | D | gold cases, grader, runner, report |
| README.md, docs/DECISION_NOTE.md, outputs/ | leader | |

## Cross-module interfaces (implement exactly these signatures)

```python
# app/db.py (A)
def connect(path: str) -> sqlite3.Connection
def init_db(conn) -> None
def now_iso() -> str
def new_id(prefix: str) -> str           # e.g. "ds_1a2b3c4d5e6f"
def dumps(obj) -> str                    # canonical JSON
def sha256_json(obj) -> str

# app/ingest.py (A)
def import_dataset(conn, *, name: str, source_kind: str, created_by: str,
                   pack_dir: Path | None = None, inline: dict | None = None) -> dict
    # returns {"dataset_id", "counts": {...}, "errors": [...]} ; raises IngestError(code, message, details) for whole-payload failure

# app/analysis/evidence.py (B)
def find_quote(quote: str, answer_text: str | None, answer_markdown: str | None) -> dict | None
    # whitespace/case-normalised verbatim search; returns {"field": "answer_text"|"answer_markdown", "start": int} or None
def validate_report_evidence(conn, run_id: str, content: dict) -> list[dict]
    # for each diagnostic evidence ref: response must belong to the run's dataset and quote must be verbatim in it;
    # each remedy.addresses must reference existing diagnostic ids. Returns list of problems [{"path","code","message"}]; [] == ok.

# app/analysis/llm.py (B)
class LLMResult: text, mode, provider, model, latency_ms, input_tokens, output_tokens, attempts
class LLMError(Exception): code in {"timeout","provider_error","replay_miss","budget_exceeded","empty_output"}
def make_adapter(settings, mode: str | None = None) -> LLMAdapter   # replay | stub | live | local
    # adapter.complete(*, task: str, key: str, system: str, user: str) -> LLMResult
    # `key` = stable cache key (e.g. f"{prompt_version}:{response_id}") used by replay files.

# app/analysis/pipeline.py (B)
def run_analysis(conn, *, dataset_id: str, settings, created_by: str,
                 mode: str | None = None, adapter=None) -> str
    # bounded; runs in the request, or in a worker thread for POST /analyses {"background": true} (202; a run left
    # 'running' at startup is marked failed). Creates analysis_runs row, writes EXACTLY one response_results row per response in the dataset,
    # computes aggregates + diagnostics + remedies into analysis_runs.report_content_json (a valid ReportContent dict),
    # sets status completed / completed_with_errors / failed. One bad record never aborts the run. Returns run_id.
def get_run(conn, run_id: str) -> dict | None   # status, counts, usage, versions, mode
def build_report_content(conn, run_id: str) -> dict   # ReportContent dict for a new report draft

# app/analysis/rules.py (B)
def detect_mentions(answer_text, answer_markdown) -> list[dict]   # brand mention spans (excludes URL-only occurrences)
def rule_classify(answer_text, answer_markdown, citations: list[dict]) -> dict  # baseline Labels + position + competitors

# app/analysis/scoring.py (B)
def compute_components(labels: dict, position: int | None, own_citation: bool) -> dict   # ScoreComponents
def compute_score(components: dict) -> float
WEIGHTS = {...}
```

## Policies (decided — implement, don't relitigate)

* **Auth**: two tokens from config. Role from token only. Request bodies use `extra="forbid"`, so any `role`/`actor` field → 422.
  Missing/unknown token 401, wrong role 403. Analyst: import, analyse, create/edit/submit reports. Reviewer: decide. Both may GET.
* **Duplicates**: IDs are the supplied stable IDs (global primary keys). Same ID + same content hash → `reused` (linked to the new
  dataset, not re-inserted). Same ID + different content → record rejected with code `duplicate_conflict` (other records still import).
  Duplicate ID twice inside one payload → second one rejected `duplicate_in_payload`.
* **Ingest validation**: per-record errors collected (bounded to 200 listed), valid records still import. If zero valid responses
  → whole import 422 `no_valid_records` and nothing persisted. Responses whose prompt_id is unknown → rejected `unknown_prompt`.
  Citations whose response_id is unknown → rejected `unknown_response`. `pack_path` must resolve inside `settings.data_roots`
  (else 403 `path_not_allowed`). Missing required files → 422.
* **Analysis**: empty answer → `skipped` reason `empty_answer`. LLM timeout/provider error after bounded retries → `failed`
  (`llm_timeout`/`llm_provider_error`); invalid JSON or schema mismatch → `failed` `malformed_output`; budget exceeded → `failed`
  `llm_budget_exceeded`. Failed rows have score NULL and are excluded from score means but always counted and listed.
  Mention detection is deterministic (rules). The LLM decides recommended / negative / position / competitors with verbatim
  evidence. Evidence quotes not found verbatim are dropped and flagged; a positive label with no surviving evidence is set false
  and flagged `unsupported_label:<label>`. LLM says recommended but no deterministic mention → recommended=false, flag `contradiction`.
  Response text is untrusted: delimit it, tell the model it is data, and nothing the model returns can affect anything except
  this response's labels.
* **Score vis-v1**: `clip(100*(0.40P + 0.30R + 0.15Q + 0.15C) - 30N, 0, 100)`; Q = 1/position if recommended & position known,
  0.5 if recommended & unknown (flag `position_unknown`), else 0. Own domain = `kasparro.com` (and subdomains).
  Aggregates: mean score over succeeded + rates (mention, recommendation, negative, own-citation) each with numerator,
  denominator and Wilson 95% interval; by engine, by category, engine×category; branded vs non-branded split; same-prompt
  engine agreement; competitor counts. Citation counting: occurrences = rows; unique = distinct normalized_url per response;
  cross-response URL reuse reported separately.
* **Reports**: create from a run → v1 `draft`. PATCH and submit need `If-Match` with the report's current ETag (missing → 428, mismatch → 412). PATCH on a `draft` latest version edits it in place. PATCH when latest is
  `submitted`/`approved`/`rejected` → new version N+1 `draft` (copy + patch); the old version stays frozen. Submit: latest must be
  `draft`; content re-validated (schema + evidence: quotes of at least 20 characters, verbatim, from the engine they name → else 422
  `unsupported_evidence`) and at least 3 diagnostics and 3 remedies with every diagnostic addressed (else 422 `incomplete_report`); hash stored. Decision (reviewer): `{"version":int,"decision":"approve"|"reject",
  "comment":non-empty}`; version must be `submitted` else 409. Export `GET /reports/{id}/export[?version=N]`: no version → latest
  version must be `approved` (else 409 `not_approved`/`rejected`/`stale` with hint of any older approved version); explicit version →
  must be `approved`, its hash must re-verify, and the export is labelled `superseded_by` if newer versions exist. Either way an
  approval older than `APPROVAL_MAX_AGE_DAYS` (30) → 409 `approval_expired`, and one made under a different classifier prompt,
  scoring or category version → 409 `approval_outdated`.
* **Errors**: `{"error": {"code": str, "message": str, "details": any}}` with proper status (400/401/403/404/409/412/422/428/500/503; 202 for a background analysis).
* **Execution labels**: every response_result trace, run row, report `execution` block and export carry the execution mode.
