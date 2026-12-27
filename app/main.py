"""FastAPI application: routes, auth wiring and structured errors.

Run:  .venv/bin/uvicorn app.main:app --reload     (OpenAPI docs at /docs)

Every error, including FastAPI's own validation and routing errors, is returned as
{"error": {"code": str, "message": str, "details": any}} with a meaningful status code.
Unexpected exceptions become 500 "internal_error" without leaking a stack trace.

Analysis runs synchronously inside the request by default (bounded by the LLM call budget and
timeouts in config). With {"background": true} it returns 202 at once and runs in a worker thread
with its own connection; poll GET /analyses/{id}. A run left 'running' by a restart is marked
failed at startup. Single process only: no external queue.
"""
from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Any, Iterator, Literal

from fastapi import Depends, FastAPI, Header, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import reports
from app.auth import AuthError, current_identity, require_role
from app.config import Identity, Settings, load_settings
from app.db import connect, init_db, schema_version
from app.ingest import IngestError, get_dataset, import_dataset, resolve_pack_dir

log = logging.getLogger("kasparro")

STATIC_DIR = Path(__file__).resolve().parent / "static"   # review console (plain HTML/CSS/JS, no build step)


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, details=None):
        super().__init__(message)
        self.status, self.code, self.message, self.details = status, code, message, details


# ---------------------------------------------------------------------------- request bodies
class _Body(BaseModel):
    """All request bodies reject unknown fields, so a 'role' or 'actor' field is a 422."""
    model_config = ConfigDict(extra="forbid")


class DatasetCreate(_Body):
    name: str = Field(min_length=1, max_length=200)
    source_kind: Literal["real_pack", "synthetic", "fixture", "inline"]
    pack_path: str | None = Field(default=None, description="Directory inside a configured data root")
    prompts: list[Any] | None = None
    responses: list[Any] | None = None
    citations: list[Any] | None = None
    run_meta: dict | None = None


class AnalysisCreate(_Body):
    dataset_id: str = Field(min_length=1)
    mode: Literal["replay", "stub", "live", "local"] | None = None
    background: bool = Field(default=False, description="Return 202 at once and run in a worker thread; poll GET /analyses/{id}")


class ReportCreate(_Body):
    analysis_run_id: str = Field(min_length=1)


class ReportPatch(_Body):
    """Only these fields are editable. Lists replace the existing list wholesale."""
    summary: str | None = None
    diagnostics: list[dict] | None = None
    remedies: list[dict] | None = None
    analyst_notes: str | None = None


class DecisionBody(_Body):
    version: int = Field(ge=1)
    decision: Literal["approve", "reject"]
    comment: str = Field(max_length=5000)


# ---------------------------------------------------------------------------- helpers
def _error(status: int, code: str, message: str, details=None) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message, "details": details}})


def get_conn(request: Request) -> Iterator:
    """One sqlite connection per request, always closed."""
    conn = connect(request.app.state.settings.database_path)
    try:
        yield conn
    finally:
        conn.close()


def _json_col(value):
    return json.loads(value) if value else None


def _pipeline():
    try:
        from app.analysis import pipeline
    except ImportError as exc:
        raise ApiError(503, "analysis_unavailable", f"Analysis pipeline not importable: {exc}")
    return pipeline


HTTP_CODES = {400: "bad_request", 401: "unauthorized", 403: "forbidden", 404: "not_found",
              405: "method_not_allowed", 409: "conflict", 412: "precondition_failed", 422: "validation_error",
              428: "precondition_required"}


def _install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    @app.exception_handler(reports.ReportError)
    @app.exception_handler(IngestError)
    @app.exception_handler(AuthError)
    async def _domain(_: Request, exc):
        return _error(exc.status, exc.code, exc.message, getattr(exc, "details", None))

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError):
        details = [{"loc": list(e.get("loc", [])), "msg": e.get("msg"), "type": e.get("type")} for e in exc.errors()]
        return _error(422, "validation_error", "Request validation failed", details)

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException):
        return _error(exc.status_code, HTTP_CODES.get(exc.status_code, "http_error"), str(exc.detail))

    @app.exception_handler(Exception)
    async def _unexpected(_: Request, exc: Exception):
        log.exception("Unhandled error")
        return _error(500, "internal_error", "Internal server error")


# ---------------------------------------------------------------------------- app factory
def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    if settings.dev_tokens_in_use and not settings.allow_dev_tokens:
        raise RuntimeError("Refusing to start with the public placeholder tokens: set ANALYST_TOKEN and REVIEWER_TOKEN "
                           "(or ALLOW_DEV_TOKENS=true for a local demo only)")
    if settings.dev_tokens_in_use:
        log.warning("Running with the public placeholder tokens (ALLOW_DEV_TOKENS=true): local demo only")
    app = FastAPI(
        title="Kasparro AI-visibility review service",
        version="1.0.0",
        description="Import archived AI answers, analyse visibility, and control export through human review. "
                    "Authenticate with `Authorization: Bearer <token>` (analyst or reviewer token from config).",
    )
    app.state.settings = settings
    conn = connect(settings.database_path)
    try:
        init_db(conn)
        try:
            from app.analysis.pipeline import fail_interrupted_runs
            n = fail_interrupted_runs(conn)
            if n:
                log.warning("marked %d interrupted analysis run(s) as failed", n)
        except ImportError:  # pragma: no cover - pipeline not importable; routes report 503 later
            pass
    finally:
        conn.close()
    _install_error_handlers(app)
    _register_routes(app)
    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app


def _register_routes(app: FastAPI) -> None:  # noqa: C901 - flat list of routes
    analyst = require_role("analyst")
    reviewer = require_role("reviewer")

    @app.get("/", include_in_schema=False)
    def console():
        """Review console: a browser client of this API. It holds no authority of its own; every action it offers
        is the same authenticated request, and the backend decides."""
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/me", tags=["meta"])
    def whoami(who: Identity = Depends(current_identity)):
        """The identity and role the presented token maps to (from backend configuration)."""
        return {"name": who.name, "role": who.role}

    @app.get("/health", tags=["meta"])
    def health(request: Request, conn=Depends(get_conn)):
        s: Settings = request.app.state.settings
        return {"status": "ok", "db": "ok", "schema_version": schema_version(conn), "llm_mode": s.llm_mode,
                "dev_tokens": s.dev_tokens_in_use}

    # ---- datasets
    @app.post("/datasets", status_code=201, tags=["datasets"])
    def create_dataset(body: DatasetCreate, request: Request, who: Identity = Depends(analyst), conn=Depends(get_conn)):
        """Import a pack directory (`pack_path`) or inline records. Per-record errors are listed;
        zero valid responses -> 422 `no_valid_records` and nothing persisted."""
        inline_given = any(x is not None for x in (body.prompts, body.responses, body.citations))
        if (body.pack_path is None) == (not inline_given):
            raise ApiError(422, "validation_error", "Provide either pack_path or inline prompts/responses/citations")
        pack_dir = resolve_pack_dir(body.pack_path, request.app.state.settings.data_roots) if body.pack_path else None
        inline = {"prompts": body.prompts, "responses": body.responses, "citations": body.citations} if inline_given else None
        result = import_dataset(conn, name=body.name, source_kind=body.source_kind, created_by=who.name,
                                pack_dir=pack_dir, inline=inline, run_meta=body.run_meta)
        return {**get_dataset(conn, result["dataset_id"]), "errors_total": result["errors_total"]}

    @app.get("/datasets", tags=["datasets"])
    def list_datasets(_: Identity = Depends(current_identity), conn=Depends(get_conn)):
        """Imported datasets, newest first (counts only; GET /datasets/{id} has the per-record errors)."""
        rows = conn.execute("SELECT id, name, source_kind, created_by, created_at, counts_json FROM datasets "
                            "ORDER BY created_at DESC LIMIT 200").fetchall()
        return {"items": [{"id": r["id"], "name": r["name"], "source_kind": r["source_kind"], "created_by": r["created_by"],
                           "created_at": r["created_at"], "counts": _json_col(r["counts_json"]),
                           "synthetic": r["source_kind"] == "synthetic"} for r in rows]}

    @app.get("/datasets/{dataset_id}", tags=["datasets"])
    def read_dataset(dataset_id: str, _: Identity = Depends(current_identity), conn=Depends(get_conn)):
        ds = get_dataset(conn, dataset_id)
        if ds is None:
            raise ApiError(404, "not_found", f"Dataset {dataset_id!r} not found")
        return ds

    # ---- analyses
    @app.post("/analyses", status_code=201, tags=["analyses"])
    def create_analysis(body: AnalysisCreate, request: Request, response: Response, who: Identity = Depends(analyst),
                        conn=Depends(get_conn)):
        """Run an analysis. `mode` may be replay, stub, or the configured LLM_MODE. Synchronous by default (201 with the
        finished run); with `background: true`, 202 with the run in status `running`."""
        s: Settings = request.app.state.settings
        allowed = sorted({s.llm_mode, "replay", "stub"})
        if body.mode is not None and body.mode not in allowed:
            raise ApiError(422, "mode_not_allowed", f"mode {body.mode!r} not enabled by configuration", {"allowed": allowed})
        if body.background and s.database_path == ":memory:":
            raise ApiError(422, "background_unavailable", "Background runs need a file database (DATABASE_PATH)")
        if conn.execute("SELECT 1 FROM datasets WHERE id=?", (body.dataset_id,)).fetchone() is None:
            raise ApiError(404, "not_found", f"Dataset {body.dataset_id!r} not found")
        pipeline = _pipeline()
        from app.analysis.llm import LLMError  # adapter construction fails fast, e.g. live mode without a key
        try:
            run_id, adapter = pipeline.start_run(conn, dataset_id=body.dataset_id, settings=s, created_by=who.name,
                                                 mode=body.mode)
        except LLMError as e:
            raise ApiError(503, "model_unavailable",
                           "The configured model adapter cannot run; no analysis run was created. "
                           "Use mode 'replay' or 'stub', or configure the adapter (see .env.example).",
                           {"adapter_error": getattr(e, "code", "provider_error")})
        if body.background:
            threading.Thread(target=pipeline.execute_run_in_background, name=f"analysis-{run_id}", daemon=True,
                             args=(s.database_path,), kwargs={"run_id": run_id, "dataset_id": body.dataset_id,
                                                               "settings": s, "adapter": adapter}).start()
            response.status_code = 202
            return pipeline.get_run(conn, run_id)
        err = pipeline.execute_run_guarded(conn, run_id=run_id, dataset_id=body.dataset_id, settings=s, adapter=adapter)
        if err:
            raise ApiError(500, "analysis_failed", "The analysis run crashed and was marked failed; see GET /analyses/{id}",
                           {"run_id": run_id})
        return pipeline.get_run(conn, run_id)

    @app.get("/analyses", tags=["analyses"])
    def list_analyses(dataset_id: str | None = None, _: Identity = Depends(current_identity), conn=Depends(get_conn)):
        """Analysis runs, newest first, optionally for one dataset."""
        where, args = ("WHERE dataset_id=?", [dataset_id]) if dataset_id else ("", [])
        rows = conn.execute(f"SELECT id, dataset_id, status, execution_mode, llm_provider, llm_model, scoring_version, "
                            f"category_version, classifier_prompt_version, counts_json, created_by, started_at, finished_at "
                            f"FROM analysis_runs {where} ORDER BY started_at DESC LIMIT 200", args).fetchall()
        return {"items": [{"id": r["id"], "dataset_id": r["dataset_id"], "status": r["status"],
                           "execution_mode": r["execution_mode"], "provider": r["llm_provider"], "model": r["llm_model"],
                           "versions": {"classifier_prompt": r["classifier_prompt_version"], "scoring": r["scoring_version"],
                                        "category": r["category_version"]},
                           "counts": _json_col(r["counts_json"]), "created_by": r["created_by"],
                           "started_at": r["started_at"], "finished_at": r["finished_at"]} for r in rows]}

    @app.get("/analyses/{run_id}", tags=["analyses"])
    def read_analysis(run_id: str, _: Identity = Depends(current_identity), conn=Depends(get_conn)):
        run = _pipeline().get_run(conn, run_id)
        if run is None:
            raise ApiError(404, "not_found", f"Analysis run {run_id!r} not found")
        return run

    @app.get("/analyses/{run_id}/results", tags=["analyses"])
    def read_results(run_id: str, status: Literal["succeeded", "failed", "skipped"] | None = None,
                     limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0),
                     _: Identity = Depends(current_identity), conn=Depends(get_conn)):
        """Per-response results (one row per response: succeeded, failed with reason, or skipped)."""
        if conn.execute("SELECT 1 FROM analysis_runs WHERE id=?", (run_id,)).fetchone() is None:
            raise ApiError(404, "not_found", f"Analysis run {run_id!r} not found")
        where, args = "rr.run_id=?", [run_id]
        if status:
            where, args = where + " AND rr.status=?", args + [status]
        total = conn.execute(f"SELECT COUNT(*) FROM response_results rr WHERE {where}", args).fetchone()[0]
        rows = conn.execute(f"SELECT rr.*, r.engine, r.prompt_id FROM response_results rr "
                            f"JOIN responses r ON r.response_id = rr.response_id "
                            f"WHERE {where} ORDER BY rr.response_id LIMIT ? OFFSET ?", args + [limit, offset]).fetchall()
        return {"run_id": run_id, "total": total, "limit": limit, "offset": offset,
                "items": [_result_row(r) for r in rows]}

    @app.get("/responses/{response_id}", tags=["datasets"])
    def read_response(response_id: str, _: Identity = Depends(current_identity), conn=Depends(get_conn)):
        """One archived answer as stored (both text views), its prompt and its supplied citations, so evidence quotes
        can be read in context. Values are source data, returned verbatim; unknown model/dates stay null."""
        r = conn.execute("SELECT r.response_id, r.prompt_id, r.engine, r.model, r.captured_at, r.answer_text, "
                         "r.answer_markdown, p.text AS prompt_text FROM responses r "
                         "JOIN prompts p ON p.prompt_id = r.prompt_id WHERE r.response_id=?", (response_id,)).fetchone()
        if r is None:
            raise ApiError(404, "not_found", f"Response {response_id!r} not found")
        cites = conn.execute("SELECT url, domain, title, position, source_location, published_at FROM citations "
                             "WHERE response_id=? ORDER BY position IS NULL, position, url", (response_id,)).fetchall()
        return {**dict(r), "citations": [dict(c) for c in cites]}

    # ---- reports
    @app.get("/reports", tags=["reports"])
    def list_reports(_: Identity = Depends(current_identity), conn=Depends(get_conn)):
        """Reports, newest first, with the latest version's state and the latest approved version."""
        rows = conn.execute(
            "SELECT rp.id, rp.analysis_run_id, rp.created_by, rp.created_at, "
            "(SELECT MAX(version) FROM report_versions v WHERE v.report_id = rp.id) AS latest_version, "
            "(SELECT state FROM report_versions v WHERE v.report_id = rp.id ORDER BY version DESC LIMIT 1) AS latest_state, "
            "(SELECT MAX(version) FROM report_versions v WHERE v.report_id = rp.id AND state = 'approved') "
            "AS latest_approved_version FROM reports rp ORDER BY rp.created_at DESC LIMIT 200").fetchall()
        return {"items": [dict(r) for r in rows]}

    @app.post("/reports", status_code=201, tags=["reports"])
    def create_report(body: ReportCreate, who: Identity = Depends(analyst), conn=Depends(get_conn)):
        _pipeline()
        return reports.create_report(conn, body.analysis_run_id, who.name)

    @app.get("/reports/{report_id}", tags=["reports"])
    def read_report(report_id: str, response: Response, _: Identity = Depends(current_identity), conn=Depends(get_conn)):
        """Latest version and every version's state. The `etag` (also the ETag header) is required as If-Match
        by PATCH and submit."""
        rep = reports.get_report(conn, report_id)
        response.headers["ETag"] = f'"{rep["etag"]}"'
        return rep

    @app.get("/reports/{report_id}/versions/{version}", tags=["reports"])
    def read_version(report_id: str, version: int, _: Identity = Depends(current_identity), conn=Depends(get_conn)):
        return reports.get_version(conn, report_id, version)

    @app.patch("/reports/{report_id}", tags=["reports"])
    def patch_report(report_id: str, body: ReportPatch, response: Response,
                     if_match: str | None = Header(None, description="Current etag from GET /reports/{id}"),
                     who: Identity = Depends(analyst), conn=Depends(get_conn)):
        """Edit a draft in place; editing a submitted/approved/rejected latest version creates a new draft.
        Requires If-Match (428 if missing, 412 if the report changed since it was read)."""
        rep = reports.patch_report(conn, report_id, body.model_dump(exclude_unset=True), who.name, if_match=if_match)
        response.headers["ETag"] = f'"{rep["etag"]}"'
        return rep

    @app.post("/reports/{report_id}/submit", tags=["reports"])
    def submit_report(report_id: str, response: Response,
                      if_match: str | None = Header(None, description="Current etag from GET /reports/{id}"),
                      who: Identity = Depends(analyst), conn=Depends(get_conn)):
        """Freeze the latest draft for review. Requires If-Match, so only content the analyst has seen is submitted."""
        out = reports.submit(conn, report_id, who.name, if_match=if_match)
        response.headers["ETag"] = f'"{out["etag"]}"'
        return out

    @app.post("/reports/{report_id}/decision", tags=["reports"])
    def decide_report(report_id: str, body: DecisionBody, who: Identity = Depends(reviewer), conn=Depends(get_conn)):
        return reports.decide(conn, report_id, body.version, body.decision, body.comment, who.name)

    @app.get("/reports/{report_id}/export", tags=["reports"])
    def export_report(report_id: str, request: Request, version: int | None = Query(None, ge=1),
                      who: Identity = Depends(current_identity), conn=Depends(get_conn)):
        """Export the latest version if approved, or an explicitly named approved version."""
        return reports.export(conn, report_id, version, actor=who.name,
                              max_age_days=request.app.state.settings.approval_max_age_days)


def _result_row(r) -> dict:
    return {
        "response_id": r["response_id"], "engine": r["engine"], "prompt_id": r["prompt_id"],
        "status": r["status"], "reason": r["reason"],
        "prompt_category": r["prompt_category"], "labels": _json_col(r["labels_json"]), "position": r["position"],
        "competitors": _json_col(r["competitors_json"]), "citations": _json_col(r["citations_json"]),
        "components": _json_col(r["components_json"]), "score": r["score"], "evidence": _json_col(r["evidence_json"]),
        "flags": _json_col(r["flags_json"]), "rule_labels": _json_col(r["rule_labels_json"]),
        "trace": _json_col(r["trace_json"]),
    }


def __getattr__(name: str):
    """Lazily build the default app for `uvicorn app.main:app` (keeps imports side-effect free for tests)."""
    if name == "app":
        global app
        app = create_app()
        return app
    raise AttributeError(name)
