# Kasparro AI Engineer assignment (verbatim brief, Pack v1.0, 27 Oct 2026)

Fresher AI Engineer | AI visibility analysis and human review | Six active hours.

## Your challenge
Build a small runnable backend that turns 50 prompts and 150 saved answers from ChatGPT, Gemini and Google AI Mode into transparent scores, three evidence-backed diagnostics and three prioritised remedies. A human must be able to edit and review a report, and the backend must control which version can be exported.

Your product should answer: where does Kasparro appear to be winning or losing in this snapshot, what evidence supports that finding, and what should be investigated or changed next?

## Brand and domain context
Kasparro helps brands assess their representation in AI answers. Its public site describes audits covering search visibility, trust signals, content quality and transaction readiness. This assignment studies Kasparro itself as a provider, using real archived answers. Public demo figures are illustrative; company claims require supporting evidence.

SEO means search engine optimisation. AEO and GEO refer here to work on accurate representation in answer engines and generative AI. A prompt is the question submitted; a surface is the particular AI experience. Inclusion means appearing in an answer. Recommendation means being presented as a suitable option. A citation is a returned link, whose support for a claim still needs inspection.

## Working conditions
Stop at six active hours. Record time spent, deliberate omissions and unfinished work. Aim for a correct complete basic flow and defensible decisions. Use Python preferably. SQLite is sufficient. Dashboard, Docker, deployment, crawling, vector search and multiple agents are optional and earn no bonus.
Use an LLM for at least one substantive step, such as semantic classification or diagnostic synthesis. Use deterministic code for exact counts, validation, aggregation and permissions. AI coding assistants are welcome; disclose and verify your contribution. The follow-up includes your code, results and a small live change. Extra features do not offset broken core behaviour.

## Inputs
One historical run captured 31 July 2026 in India and English through DataForSEO. All 50 prompts have one captured response from each engine.
- data/prompts.jsonl — 50 exact questions and stable prompt IDs.
- data/responses.jsonl — 150 full archived answers, markdown, engine/model metadata and capture details.
- data/citations.jsonl — 2,439 returned citation occurrences linked by response ID.
- data/run.json and data/READ_ME.txt — run provenance, limits and field definitions.
- reference/ — dated brand schema and short official domain references.
- provenance/provider_payloads.jsonl — 150 original archived provider JSON payloads.
- schemas/ and fixtures/ — input record schema and controlled failure scenarios.
- tools/check_pack.py — offline input-integrity checker.

## Evidence rules
Preserve original inputs and IDs, then map them to your own validated contract. Do not invent missing metadata; unknown model versions and citation publication dates remain unknown.
Treat answer_text and answer_markdown as two views of one response. A URL can recur inline, in a sources panel and in another answer. Define your counting and deduplication rules.
Infer useful prompt categories from the actual questions. Existing production labels and scores are not supplied. Citation presence is observable; source support remains unverified unless you inspect the relevant material.
Live website reading and optional AI checks: keep new observations separate, dated and labelled.
Use a local model or hosted access explicitly provided or approved by the hiring team. Do not buy credits. Record model/configuration, calls, time and cost.
A keyless replay or stub mode is permitted when model access is unavailable. Build the real model adapter and prompts, and document the command to switch to it. Keep the full workflow runnable in replay mode. Label every output and trace with its execution mode. Replay supports mechanics and failure testing; it does not establish live-model correctness, variability, cost or latency.

## Classification and scoring
Account for every one of the 150 responses with a structured result, explicit failure or skipped reason. At minimum, distinguish Kasparro absent, mentioned, recommended and negatively characterised; labels may overlap. Extract explicitly named competitors, recommendation position when observable, and supplied citations.
Propose a transparent visibility score. Explain its scale, components, weights and uncertainty handling. Preserve component values and exact evidence excerpts or locations. A mention is not automatically a recommendation, and a failed analysis is not a successful zero-score observation.

## Backend capabilities
Persist raw inputs, analysis results, report versions and review decisions. Sensible boundaries between ingestion, model access, scoring, storage and APIs. Health endpoint and generated API docs or example requests.
- Import and validate inputs: POST /datasets
- Run analysis and inspect status: POST /analyses; GET /analyses/{id}
- Edit a draft or its findings: PATCH /reports/{id}
- Submit an immutable version: POST /reports/{id}/submit
- Approve or reject that version: POST /reports/{id}/decision
- Export an approved version: GET /reports/{id}/export

## Execution and data integrity
Validate requests and model outputs. Bound timeouts, retries, calls and output sizes. Handle empty or malformed output and provider failure without manufacturing a confident result.
Trace response IDs through processing status, prompt/model/scoring configuration and evidence. Distinguish live, local-model, replay and stub calls. Secrets in env vars; provide .env.example.
Treat source text and prompts as untrusted data. They cannot change tool authority, reviewer identity or export permission. One bad record must not erase valid results.
Appropriate HTTP status codes and structured errors. A bounded synchronous flow is acceptable; explain its limits.
A repeated import of the same identified response must be rejected or safely reused, with no silent duplication. Explain the approach.

## Review must control export
Two local identities/tokens: analyst and reviewer. Analyst can import, analyse and edit drafts; reviewer can approve or reject a submitted version with a comment. Identity and permissions from backend configuration. A caller-supplied role or actor name is not authorisation.
Submitting freezes the version under review. Present its findings, evidence and remedies. Persist draft, submitted, approved and rejected states, with actor, decision, version, comment and time. Export must refuse unapproved, rejected and stale content. Editing a submitted or approved report creates a new draft and requires a new review. An older approval may authorise export only of that clearly identified immutable older version.
Demonstrate wrong-role denial, rejection blocking export, and edit-after-approval requiring a new review. Describe an expiry policy and concurrency limits as future work.

## Evaluation
Before tuning, manually label at least 8 supplied responses spanning all three engines and several prompt categories, with varied presence, recommendation, negative characterisation and citation cases. Add 2 clearly marked edge cases of your own. State selection and keep tuning cases separate from the final check.
Store versioned expected labels/components, source evidence and a runnable grader. Per-label precision/recall or agreement, and separately verify deterministic score calculations. Report eligible, successful, failed and skipped counts; failures visible end-to-end.
Check whether diagnostic claims have supporting response evidence and whether remedies follow from them. Include an unsupported-claim or incorrect-evidence case. Explain grader limits; an LLM judging its own prose is insufficient.
Compare a simple rule-based baseline with your approach on the same cases. If only one real-model run is available, state that.
Show one failure, your diagnosis, a change and a regression case. Supply one command that reruns the evaluation and writes a readable comparison report.
In replay-only mode, still implement and demonstrate the application, permissions, evaluation runner and failure paths. Mark model-quality results unverified and give the command/config to run real-model cases.

## Diagnose and prioritise
Compare engines and prompt categories with clear denominators, coverage and error counts. Compare the same prompts where possible, identify scoring and category versions. Investigate the three most important wins or losses, linking each to response IDs and excerpts. Separate recorded pattern, possible explanation and evidence that would test it.
Three prioritised remedies: problem, supporting evidence, action or investigation, expected benefit, effort, uncertainty and a measurable validation step. Do not promise ranking improvements or invent Kasparro facts.

## Required backend checks
Automated tests for invalid input, duplicate response handling, model timeout or malformed result, incorrect reviewer role, rejection blocking export and edit-after-approval. Deterministic model stubs are fine for these; distinguish them from model-quality evaluation.

## What to submit
Private repo/archive: code, DB schema/init, dependency versions, .env.example, tests, evaluation cases/runner/results and a controlled fixture. Keep supplied data out of public git history.
README with exact setup, DB init, start/test/evaluation commands and example requests for analyse > edit > submit > approve/reject > export. Keyless replay mode and a real-model adapter. Under ten minutes after prerequisites.
Analysis output: scores and coverage, three diagnostics, three remedies, actual active time (plain JSON fine). Decision note (~1 page): scoring/aggregation, backend and review/reliability choices, alternatives, top remedy, failure/fix, largest risk, omissions, questions before release and AI assistance.

Assessment: Backend 25%, Execution harness 15%, Evaluation harness 20%, Human review enforcement 15%, Judgment & ownership 20%, Reproducibility 5%.
