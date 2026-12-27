# Contributing

This repository is the engineering work for a take-home assignment, published as a code sample. It is not an actively
developed product, but issues and pull requests are welcome — especially ones that find a wrong number, a gap in the
review safeguards, or a case the evaluation misses.

## Ground rules carried over from the build

These are design decisions, not accidents. A change that breaks one of them needs an argument in the pull request.

1. **No new dependencies.** The runtime is FastAPI, uvicorn, pydantic v2 and httpx; tests use pytest. Everything else
   is the standard library. `requirements.txt` is pinned and `requirements.lock.txt` holds the full freeze.
2. **Authority lives in the backend.** Role comes from which bearer token is presented, never from a request body
   (bodies are `extra="forbid"`, so a `role` or `actor` field is a 422). The browser console is a client of the same
   API and holds no authority of its own.
3. **Nothing is exported unless it was approved.** Submit, `If-Match` locking, approval expiry and the export gate are
   the product. Tests in `tests/test_review_safeguards.py` exist to keep them honest.
4. **Every number carries its denominator.** Rates are reported as numerator/denominator with a Wilson 95% interval.
   Failed responses are counted and listed, never silently scored as zero.
5. **Evidence is verbatim or it is dropped.** A quote that is not found character-for-character in the answer it names
   is removed and flagged; a positive label left with no surviving evidence is set false.
6. **Response text is untrusted input.** It is delimited and labelled as data to the model, and nothing a model returns
   can affect anything beyond that one response's labels.
7. **Supplied data stays out of git.** `pack/`, `outputs/real/`, `replay/real_*`, the real label files and `.env` are
   git-ignored. Do not add them, and do not quote the supplied answers in bulk in code, tests or docs.
8. **Versions are explicit.** The classifier prompt, scoring and category versions are recorded on every run, report
   and export; an approval lapses when they change. If you change method, bump the version.

## Working on it

```bash
python3.11 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
.venv/bin/python -m scripts.init_db
.venv/bin/pytest -q                                        # must stay green
.venv/bin/python -m eval.run_eval --pack synthetic --mode stub
```

New behaviour needs a test next to the ones for its module (`tests/test_api_*.py`, `tests/test_ingest.py`,
`tests/test_reports.py`, `tests/test_analysis_*.py`). A classifier change should be measured, not asserted: add or
update cases under `eval/cases/` and record what moved in `eval/FAILURE_LOG.md`.

Commits follow [Conventional Commits](https://www.conventionalcommits.org/) (`feat(analysis): …`, `fix(api): …`,
`docs: …`, `test: …`, `ci: …`).

## Reporting a security issue

Please do not open a public issue for anything that looks like a vulnerability in the auth, review or export path.
Open a private security advisory on this repository instead.
