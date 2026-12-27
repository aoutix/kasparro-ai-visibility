-- Kasparro AI-visibility service: SQLite schema (schema_version 1).
-- Applied idempotently by app.db.init_db(). All timestamps are UTC ISO-8601 strings.
-- JSON columns hold UTF-8 JSON text.

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
INSERT OR IGNORE INTO schema_meta (key, value) VALUES ('schema_version', '1');

-- One import call = one dataset. Records are linked to datasets via dataset_* tables
-- so a re-import of an identical record is REUSED (linked), never duplicated.
CREATE TABLE IF NOT EXISTS datasets (
    id               TEXT PRIMARY KEY,
    name             TEXT NOT NULL,
    source_kind      TEXT NOT NULL CHECK (source_kind IN ('real_pack', 'synthetic', 'fixture', 'inline')),
    source_ref       TEXT,                 -- pack path or 'inline'
    created_by       TEXT NOT NULL,
    created_at       TEXT NOT NULL,
    counts_json      TEXT NOT NULL,        -- {"prompts":{"new":..,"reused":..,"rejected":..}, "responses":{...}, "citations":{...}}
    errors_json      TEXT NOT NULL,        -- per-record validation errors (bounded list)
    run_meta_json    TEXT                  -- run.json provenance, verbatim, if supplied
);

-- Raw inputs. Primary keys are the SUPPLIED stable IDs. raw_json keeps the original record verbatim.
CREATE TABLE IF NOT EXISTS prompts (
    prompt_id        TEXT PRIMARY KEY,
    text             TEXT NOT NULL,
    content_sha256   TEXT NOT NULL,
    raw_json         TEXT NOT NULL,
    first_dataset_id TEXT NOT NULL REFERENCES datasets(id)
);

CREATE TABLE IF NOT EXISTS responses (
    response_id      TEXT PRIMARY KEY,
    prompt_id        TEXT NOT NULL REFERENCES prompts(prompt_id),
    engine           TEXT NOT NULL CHECK (engine IN ('chatgpt', 'gemini', 'google_ai_mode')),
    answer_text      TEXT,                 -- may be empty; empty answers are SKIPPED in analysis, never scored 0
    answer_markdown  TEXT,
    model            TEXT,                 -- NULL when the source says unknown/omits it; never invented
    captured_at      TEXT,
    content_sha256   TEXT NOT NULL,        -- sha256 of canonical JSON of raw record; drives duplicate policy
    raw_json         TEXT NOT NULL,
    first_dataset_id TEXT NOT NULL REFERENCES datasets(id)
);
CREATE INDEX IF NOT EXISTS ix_responses_prompt ON responses(prompt_id);

CREATE TABLE IF NOT EXISTS citations (
    citation_key     TEXT PRIMARY KEY,     -- supplied citation id, else sha256(response_id|position|url|source_location)
    response_id      TEXT NOT NULL REFERENCES responses(response_id),
    url              TEXT NOT NULL,
    normalized_url   TEXT NOT NULL,        -- lowercased scheme/host, no fragment, no utm_*, no trailing slash
    domain           TEXT NOT NULL,        -- registrable-ish host without leading www.
    title            TEXT,
    position         INTEGER,
    source_location  TEXT,                 -- 'inline' | 'sources_panel' | 'unknown' (as supplied/mapped)
    published_at     TEXT,                 -- NULL when unknown; never invented
    content_sha256   TEXT NOT NULL,
    raw_json         TEXT NOT NULL,
    first_dataset_id TEXT NOT NULL REFERENCES datasets(id)
);
CREATE INDEX IF NOT EXISTS ix_citations_response ON citations(response_id);

CREATE TABLE IF NOT EXISTS dataset_prompts   (dataset_id TEXT NOT NULL REFERENCES datasets(id), prompt_id   TEXT NOT NULL REFERENCES prompts(prompt_id),     link TEXT NOT NULL CHECK (link IN ('new','reused')), PRIMARY KEY (dataset_id, prompt_id));
CREATE TABLE IF NOT EXISTS dataset_responses (dataset_id TEXT NOT NULL REFERENCES datasets(id), response_id TEXT NOT NULL REFERENCES responses(response_id), link TEXT NOT NULL CHECK (link IN ('new','reused')), PRIMARY KEY (dataset_id, response_id));
CREATE TABLE IF NOT EXISTS dataset_citations (dataset_id TEXT NOT NULL REFERENCES datasets(id), citation_key TEXT NOT NULL REFERENCES citations(citation_key), link TEXT NOT NULL CHECK (link IN ('new','reused')), PRIMARY KEY (dataset_id, citation_key));

-- One analysis over one dataset, with the exact configuration that produced it.
CREATE TABLE IF NOT EXISTS analysis_runs (
    id                         TEXT PRIMARY KEY,
    dataset_id                 TEXT NOT NULL REFERENCES datasets(id),
    status                     TEXT NOT NULL CHECK (status IN ('running', 'completed', 'completed_with_errors', 'failed')),
    execution_mode             TEXT NOT NULL CHECK (execution_mode IN ('replay', 'stub', 'live', 'local')),
    llm_provider               TEXT,
    llm_model                  TEXT,
    classifier_prompt_version  TEXT NOT NULL,
    synthesis_prompt_version   TEXT NOT NULL,
    scoring_version            TEXT NOT NULL,
    category_version           TEXT NOT NULL,
    config_json                TEXT NOT NULL,   -- bounds, weights, adapter settings (no secrets)
    counts_json                TEXT,            -- {"eligible":..,"succeeded":..,"failed":..,"skipped":..}
    llm_usage_json             TEXT,            -- {"calls":..,"input_tokens":..,"output_tokens":..,"latency_ms_total":..,"cost_usd": null|float}
    report_content_json        TEXT,            -- aggregate scores + diagnostics + remedies produced by the run
    error                      TEXT,
    created_by                 TEXT NOT NULL,
    started_at                 TEXT NOT NULL,
    finished_at                TEXT
);

-- Exactly one row per (run, eligible response): succeeded, failed (with reason) or skipped (with reason).
CREATE TABLE IF NOT EXISTS response_results (
    run_id             TEXT NOT NULL REFERENCES analysis_runs(id),
    response_id        TEXT NOT NULL REFERENCES responses(response_id),
    status             TEXT NOT NULL CHECK (status IN ('succeeded', 'failed', 'skipped')),
    reason             TEXT,               -- required when failed/skipped, e.g. 'llm_timeout', 'malformed_output', 'empty_answer'
    prompt_category    TEXT,
    labels_json        TEXT,               -- {"mentioned":bool,"recommended":bool,"negative":bool,"absent":bool}
    position           INTEGER,            -- 1-based recommendation position when observable, else NULL
    competitors_json   TEXT,               -- ["Name", ...] explicitly named
    citations_json     TEXT,               -- {"total_occurrences":..,"unique_urls":..,"own_domain":bool,"domains":[...]}
    components_json    TEXT,               -- scoring components, see app/contracts.py ScoreComponents
    score              REAL,               -- NULL unless succeeded
    evidence_json      TEXT,               -- [{"label":..,"quote":..,"field":"answer_text|answer_markdown","start":int}]
    flags_json         TEXT,               -- ["unsupported_label:recommended", "input_truncated", ...]
    rule_labels_json   TEXT,               -- rule-baseline labels for the same response (comparison)
    trace_json         TEXT NOT NULL,      -- {"execution_mode","provider","model","prompt_version","attempts","latency_ms","raw_output_excerpt"}
    PRIMARY KEY (run_id, response_id)
);

-- Reports and their immutable-once-submitted versions.
CREATE TABLE IF NOT EXISTS reports (
    id               TEXT PRIMARY KEY,
    analysis_run_id  TEXT NOT NULL REFERENCES analysis_runs(id),
    created_by       TEXT NOT NULL,
    created_at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS report_versions (
    report_id        TEXT NOT NULL REFERENCES reports(id),
    version          INTEGER NOT NULL,
    state            TEXT NOT NULL CHECK (state IN ('draft', 'submitted', 'approved', 'rejected')),
    content_json     TEXT NOT NULL,
    content_sha256   TEXT NOT NULL,      -- recomputed at submit; export re-verifies it
    parent_version   INTEGER,
    created_by       TEXT NOT NULL,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    submitted_by     TEXT,
    submitted_at     TEXT,
    PRIMARY KEY (report_id, version)
);

CREATE TABLE IF NOT EXISTS review_decisions (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id        TEXT NOT NULL REFERENCES reports(id),
    version          INTEGER NOT NULL,
    decision         TEXT NOT NULL CHECK (decision IN ('approved', 'rejected')),
    actor            TEXT NOT NULL,
    comment          TEXT NOT NULL CHECK (length(trim(comment)) > 0),
    content_sha256   TEXT NOT NULL,      -- hash of the exact version content that was decided on
    decided_at       TEXT NOT NULL,
    FOREIGN KEY (report_id, version) REFERENCES report_versions(report_id, version)
);

CREATE TABLE IF NOT EXISTS audit_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    at         TEXT NOT NULL,
    actor      TEXT NOT NULL,
    action     TEXT NOT NULL,
    target     TEXT,
    detail_json TEXT
);
