"""Dataset import: load a pack directory or an inline payload, alias-map, validate, persist.

Policies (DESIGN.md, implemented here):

* Source field names are mapped through `ingest_mapping.json`; the original record is kept
  verbatim in `raw_json`. Unknown/blank optional metadata (model, published_at, ...) becomes
  NULL. We never invent values.
* Validation is per record. A bad record (malformed JSON line, missing field, unknown engine,
  unknown prompt/response reference) is listed as an error and skipped; valid records still
  import. Only the first MAX_LISTED_ERRORS errors are listed, all are counted.
* Duplicates. Supplied IDs are global primary keys. A record whose ID already exists with the
  same content hash is REUSED (linked to the new dataset, not re-inserted). A record whose ID
  exists with a different hash is rejected `duplicate_conflict`. The second occurrence of an
  ID inside one payload is rejected `duplicate_in_payload`.
* References are resolved within the payload: a response must reference a prompt accepted in
  this import, a citation a response accepted in this import. A dataset is therefore
  self-contained and its analysis never silently depends on an earlier import.
* The whole call is one transaction. If it ends with zero valid responses it is rolled back
  and `IngestError("no_valid_records")` is raised, so a failed import leaves no trace.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import ValidationError

from app.config import PROJECT_ROOT
from app.contracts import CitationRecord, PromptRecord, ResponseRecord
from app.db import audit, dumps, new_id, now_iso, sha256_json, transaction

MAPPING_PATH = Path(__file__).resolve().parent / "ingest_mapping.json"
MAX_LISTED_ERRORS = 200
MAX_RECORDS_PER_FILE = 200_000
SOURCE_KINDS = ("real_pack", "synthetic", "fixture", "inline")
FILES = {"prompt": "prompts.jsonl", "response": "responses.jsonl", "citation": "citations.jsonl"}
REQUIRED_FILES = ("prompt", "response")   # citations.jsonl is optional (a pack may have none)


class IngestError(Exception):
    """Whole-payload failure. Nothing is persisted when this is raised."""

    def __init__(self, code: str, message: str, details=None, status: int = 422):
        super().__init__(message)
        self.code, self.message, self.details, self.status = code, message, details, status


# ---------------------------------------------------------------------------- mapping
def load_mapping(path: Path = MAPPING_PATH) -> dict:
    return json.loads(path.read_text())


def _norm_token(value: str) -> str:
    return value.strip().lower().replace("-", "_").replace(" ", "_")


def _get_path(record: dict, key: str):
    """Fetch a possibly dotted key ('meta.model') from a record; None when absent."""
    cur = record
    for part in key.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _first(record: dict, aliases: list[str]):
    for key in aliases:
        value = _get_path(record, key)
        if value is not None:
            return value
    return None


class Mapper:
    """Turns a raw source record into the kwargs of a canonical contract model."""

    def __init__(self, mapping: dict):
        self.fields = mapping["fields"]
        self.unknown = {v.lower() for v in mapping["unknown_values"]}
        self.engines = {_norm_token(a): canon for canon, al in mapping["engine_aliases"].items() for a in al + [canon]}
        self.locations = {_norm_token(a): canon for canon, al in mapping["source_location_aliases"].items() for a in al + [canon]}
        self.version = mapping.get("mapping_version", "unversioned")

    def _optional(self, value):
        """Unknown/blank optional metadata -> None (never invented)."""
        if value is None:
            return None
        if isinstance(value, str) and value.strip().lower() in self.unknown:
            return None
        return value if not isinstance(value, (int, float)) or isinstance(value, bool) else str(value)

    @staticmethod
    def _id(value):
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return str(value)
        return value

    def map(self, kind: str, raw: dict) -> dict:
        f = {name: _first(raw, aliases) for name, aliases in self.fields[kind].items()}
        out: dict = {"raw": raw}
        if kind == "prompt":
            out.update(prompt_id=self._id(f["prompt_id"]), text=f["text"])
        elif kind == "response":
            engine = f["engine"]
            if isinstance(engine, str):
                engine = self.engines.get(_norm_token(engine), engine)
            out.update(
                response_id=self._id(f["response_id"]), prompt_id=self._id(f["prompt_id"]), engine=engine,
                answer_text=f["answer_text"], answer_markdown=f["answer_markdown"],
                model=self._optional(f["model"]), captured_at=self._optional(f["captured_at"]),
            )
        else:
            loc = f["source_location"]
            if isinstance(loc, str):
                loc = self.locations.get(_norm_token(loc), "unknown")
            else:
                loc = "unknown"
            out.update(
                citation_id=self._id(self._optional(f["citation_id"])), response_id=self._id(f["response_id"]),
                url=f["url"], title=self._optional(f["title"]), position=f["position"],
                source_location=loc, published_at=self._optional(f["published_at"]),
            )
        return out


# ---------------------------------------------------------------------------- URLs
def normalize_url(url: str) -> tuple[str, str]:
    """Return (normalized_url, domain).

    normalized: lowercase scheme and host, fragment dropped, utm_* query params dropped,
    trailing slash stripped. domain: host without a leading 'www.'. Raises ValueError when
    there is no host (not a usable URL).
    """
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower()
    if not parts.scheme or not host:
        raise ValueError("URL has no scheme or host")
    netloc = host + (f":{parts.port}" if parts.port else "")
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                       if not k.lower().startswith("utm_")])
    path = parts.path.rstrip("/")
    normalized = urlunsplit((parts.scheme.lower(), netloc, path, query, ""))
    domain = host[4:] if host.startswith("www.") else host
    return normalized, domain


# ---------------------------------------------------------------------------- loading
def _read_jsonl(path: Path, kind: str, errors: "ErrorSink") -> list[tuple[dict, dict]]:
    """Parse a JSONL file. Returns [(raw_record, location)]; bad lines become errors."""
    out = []
    with path.open("rb") as fh:                      # bytes: one bad byte sequence is a line error, not a crash
        for lineno, raw in enumerate(fh, start=1):
            loc = {"file": path.name, "line": lineno}
            try:
                line = raw.decode("utf-8-sig" if lineno == 1 else "utf-8")
            except UnicodeDecodeError as exc:
                errors.add(kind, loc, None, "invalid_utf8", f"Line is not valid UTF-8 (byte {exc.start})")
                continue
            if not line.strip():
                continue
            if lineno > MAX_RECORDS_PER_FILE:
                errors.add(kind, loc, None, "too_many_records", f"File exceeds {MAX_RECORDS_PER_FILE} lines; rest ignored")
                break
            try:
                obj = json.loads(line)
            except json.JSONDecodeError as exc:
                errors.add(kind, loc, None, "malformed_json", f"Invalid JSON: {exc.msg} (col {exc.colno})")
                continue
            out.append((obj, loc))
    return out


def resolve_pack_dir(pack_path: str | Path, data_roots: list[Path]) -> Path:
    """Resolve a pack path (relative paths are relative to the project root) and require it,
    after resolving symlinks and '..', to be inside a configured data root."""
    try:
        p = Path(pack_path)
        if not p.is_absolute():
            p = PROJECT_ROOT / p
        p = p.resolve()
    except (ValueError, OSError) as exc:            # e.g. an embedded NUL byte, or a path too long for the OS
        raise IngestError("invalid_pack_path", f"pack_path cannot be resolved: {type(exc).__name__}", status=422)
    if not any(p == root or root in p.parents for root in data_roots):
        raise IngestError("path_not_allowed", "pack_path must be inside a configured data root",
                          {"allowed_roots": [str(r) for r in data_roots]}, status=403)
    if not p.is_dir():
        raise IngestError("pack_not_found", f"pack_path is not a directory: {pack_path}")
    return p


def _locate_files(pack_dir: Path) -> tuple[dict[str, Path], Path | None]:
    base = pack_dir / "data" if (pack_dir / "data" / FILES["response"]).exists() else pack_dir
    found = {kind: base / name for kind, name in FILES.items() if (base / name).exists()}
    missing = [FILES[k] for k in REQUIRED_FILES if k not in found]
    if missing:
        raise IngestError("missing_files", "Required pack files are missing",
                          {"missing": missing, "looked_in": [str(pack_dir / "data"), str(pack_dir)]})
    run_json = next((c for c in (base / "run.json", pack_dir / "run.json") if c.exists()), None)
    return found, run_json


def _load_pack(pack_dir: Path, errors: "ErrorSink") -> tuple[dict, dict | None]:
    files, run_json = _locate_files(pack_dir)
    records = {kind: _read_jsonl(path, kind, errors) if kind in files else [] for kind, path in
               ((k, files.get(k)) for k in FILES)}
    run_meta = None
    if run_json is not None:
        try:
            run_meta = json.loads(run_json.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            errors.add("run_meta", {"file": "run.json"}, None, "malformed_json", f"run.json is not valid JSON: {exc.msg}")
        except UnicodeDecodeError as exc:
            errors.add("run_meta", {"file": "run.json"}, None, "invalid_utf8", f"run.json is not valid UTF-8 (byte {exc.start})")
    return records, run_meta


def _load_inline(inline: dict) -> dict:
    records = {}
    for kind, key in (("prompt", "prompts"), ("response", "responses"), ("citation", "citations")):
        items = inline.get(key) or []
        if not isinstance(items, list):
            raise IngestError("invalid_payload", f"'{key}' must be a list")
        records[kind] = [(item, {"field": key, "index": i}) for i, item in enumerate(items)]
    return records


# ---------------------------------------------------------------------------- errors / counts
class ErrorSink:
    def __init__(self):
        self.items: list[dict] = []
        self.total = 0

    def add(self, kind: str, loc: dict, record_id, code: str, message: str) -> None:
        self.total += 1
        if len(self.items) < MAX_LISTED_ERRORS:
            self.items.append({"record_type": kind, **loc, "record_id": record_id, "code": code, "message": message})


def _validation_message(exc: ValidationError) -> tuple[str, str]:
    """Map a pydantic error to (code, message). An invalid engine gets its own code."""
    errs = exc.errors()
    for e in errs:
        if e["loc"] and e["loc"][0] == "engine" and e["type"] != "missing":
            return "unknown_engine", f"Unknown engine value {e.get('input')!r}"
    parts = []
    for e in errs[:5]:
        field = ".".join(str(x) for x in e["loc"])
        parts.append(f"{field}: {'missing required field' if e['type'] == 'missing' or e.get('input') is None else e['msg']}")
    code = "missing_field" if any(e["type"] == "missing" or e.get("input") is None for e in errs) else "invalid_record"
    return code, "; ".join(parts)


# ---------------------------------------------------------------------------- persistence
TABLES = {
    "prompt": ("prompts", "prompt_id", "dataset_prompts"),
    "response": ("responses", "response_id", "dataset_responses"),
    "citation": ("citations", "citation_key", "dataset_citations"),
}


def _citation_key(rec: CitationRecord) -> str:
    if rec.citation_id:
        return str(rec.citation_id)
    basis = f"{rec.response_id}|{rec.position}|{rec.url}|{rec.source_location}"
    return "c_" + hashlib.sha256(basis.encode("utf-8")).hexdigest()[:24]


def _row_values(kind: str, rec, key: str, content_hash: str, dataset_id: str) -> tuple[str, tuple]:
    raw = dumps(rec.raw)
    if kind == "prompt":
        return ("INSERT INTO prompts (prompt_id,text,content_sha256,raw_json,first_dataset_id) VALUES (?,?,?,?,?)",
                (key, rec.text, content_hash, raw, dataset_id))
    if kind == "response":
        return ("INSERT INTO responses (response_id,prompt_id,engine,answer_text,answer_markdown,model,captured_at,"
                "content_sha256,raw_json,first_dataset_id) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (key, rec.prompt_id, rec.engine, rec.answer_text, rec.answer_markdown, rec.model, rec.captured_at,
                 content_hash, raw, dataset_id))
    normalized, domain = normalize_url(rec.url)
    return ("INSERT INTO citations (citation_key,response_id,url,normalized_url,domain,title,position,source_location,"
            "published_at,content_sha256,raw_json,first_dataset_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (key, rec.response_id, rec.url, normalized, domain, rec.title, rec.position, rec.source_location,
             rec.published_at, content_hash, raw, dataset_id))


class _Importer:
    """Holds per-call state: accepted ids per kind, counts, errors."""

    MODELS = {"prompt": PromptRecord, "response": ResponseRecord, "citation": CitationRecord}

    def __init__(self, conn: sqlite3.Connection, dataset_id: str, mapper: Mapper, errors: ErrorSink):
        self.conn, self.dataset_id, self.mapper, self.errors = conn, dataset_id, mapper, errors
        self.accepted: dict[str, set[str]] = {k: set() for k in TABLES}
        self.seen: dict[str, set[str]] = {k: set() for k in TABLES}
        self.counts = {f"{k}s": {"new": 0, "reused": 0, "rejected": 0} for k in TABLES}

    def reject(self, kind, loc, rid, code, message):
        self.counts[f"{kind}s"]["rejected"] += 1
        self.errors.add(kind, loc, rid, code, message)

    def process(self, kind: str, raw, loc: dict) -> None:
        if not isinstance(raw, dict):
            return self.reject(kind, loc, None, "invalid_record", "Record must be a JSON object")
        try:
            rec = self.MODELS[kind](**self.mapper.map(kind, raw))
        except ValidationError as exc:
            rid = _first(raw, self.mapper.fields[kind][f"{kind}_id"])
            code, msg = _validation_message(exc)
            return self.reject(kind, loc, rid, code, msg)
        key = _citation_key(rec) if kind == "citation" else getattr(rec, f"{kind}_id")
        if not self._references_ok(kind, rec, key, loc):
            return
        if kind == "citation":
            try:
                normalize_url(rec.url)
            except ValueError as exc:
                return self.reject(kind, loc, key, "invalid_url", str(exc))
        if key in self.seen[kind]:
            return self.reject(kind, loc, key, "duplicate_in_payload", f"{kind} id {key!r} appears more than once in this import")
        self.seen[kind].add(key)
        self._persist(kind, rec, key, loc)

    def _references_ok(self, kind, rec, key, loc) -> bool:
        if kind == "response" and rec.prompt_id not in self.accepted["prompt"]:
            self.reject(kind, loc, key, "unknown_prompt", f"prompt_id {rec.prompt_id!r} is not among this import's valid prompts")
            return False
        if kind == "citation" and rec.response_id not in self.accepted["response"]:
            self.reject(kind, loc, key, "unknown_response", f"response_id {rec.response_id!r} is not among this import's valid responses")
            return False
        return True

    def _persist(self, kind, rec, key, loc) -> None:
        table, pk, link_table = TABLES[kind]
        content_hash = sha256_json(rec.raw)
        existing = self.conn.execute(f"SELECT content_sha256 FROM {table} WHERE {pk}=?", (key,)).fetchone()
        if existing is not None and existing["content_sha256"] != content_hash:
            return self.reject(kind, loc, key, "duplicate_conflict",
                               f"{kind} id {key!r} already exists with different content; not overwritten")
        if existing is None:
            sql, values = _row_values(kind, rec, key, content_hash, self.dataset_id)
            self.conn.execute(sql, values)
            link = "new"
        else:
            link = "reused"
        self.conn.execute(f"INSERT INTO {link_table} (dataset_id,{pk},link) VALUES (?,?,?)", (self.dataset_id, key, link))
        self.counts[f"{kind}s"][link] += 1
        self.accepted[kind].add(key)


def _check_synthetic_label(source_kind: str, records: dict, run_meta) -> None:
    """A synthetic pack must never be imported as `real_pack` (prevents mislabelled findings)."""
    if source_kind != "real_pack":
        return
    flagged = isinstance(run_meta, dict) and run_meta.get("synthetic") is True
    flagged = flagged or any(isinstance(r, dict) and r.get("synthetic") is True
                             for items in records.values() for r, _ in items)
    if flagged:
        raise IngestError("synthetic_mismatch",
                          "Records are marked synthetic but source_kind is 'real_pack'; use source_kind 'synthetic'")


# ---------------------------------------------------------------------------- entry point
def import_dataset(conn: sqlite3.Connection, *, name: str, source_kind: str, created_by: str,
                   pack_dir: Path | None = None, inline: dict | None = None,
                   run_meta: dict | None = None, mapping: dict | None = None) -> dict:
    """Import one dataset atomically. Returns {"dataset_id","counts","errors","errors_total"}.

    `pack_dir` must already be resolved/authorised (see resolve_pack_dir). Exactly one of
    pack_dir / inline must be given. Raises IngestError on whole-payload failure.
    """
    if source_kind not in SOURCE_KINDS:
        raise IngestError("invalid_source_kind", f"source_kind must be one of {SOURCE_KINDS}")
    if (pack_dir is None) == (inline is None):
        raise IngestError("invalid_payload", "Provide exactly one of pack_path or inline records")
    errors = ErrorSink()
    if pack_dir is not None:
        records, file_meta = _load_pack(Path(pack_dir), errors)
        run_meta = run_meta if run_meta is not None else file_meta
        source_ref = str(pack_dir)
    else:
        records, source_ref = _load_inline(inline), "inline"
    _check_synthetic_label(source_kind, records, run_meta)

    mapper = Mapper(mapping or load_mapping())
    dataset_id = new_id("ds")
    with transaction(conn):
        conn.execute(
            "INSERT INTO datasets (id,name,source_kind,source_ref,created_by,created_at,counts_json,errors_json,run_meta_json)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (dataset_id, name, source_kind, source_ref, created_by, now_iso(), "{}", "[]",
             dumps(run_meta) if run_meta is not None else None),
        )
        imp = _Importer(conn, dataset_id, mapper, errors)
        for kind in ("prompt", "response", "citation"):     # order matters: references resolve forwards
            for raw, loc in records[kind]:
                imp.process(kind, raw, loc)
        responses = imp.counts["responses"]
        if responses["new"] + responses["reused"] == 0:
            raise IngestError("no_valid_records", "Import contains zero valid responses; nothing was persisted",
                              {"errors": errors.items, "errors_total": errors.total, "counts": imp.counts})
        counts = {**imp.counts, "errors_total": errors.total, "mapping_version": mapper.version}
        conn.execute("UPDATE datasets SET counts_json=?, errors_json=? WHERE id=?",
                     (dumps(counts), dumps(errors.items), dataset_id))
        audit(conn, created_by, "dataset.import", dataset_id,
              {"source_kind": source_kind, "source_ref": source_ref, "counts": counts})
    return {"dataset_id": dataset_id, "counts": counts, "errors": errors.items, "errors_total": errors.total}


def get_dataset(conn: sqlite3.Connection, dataset_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM datasets WHERE id=?", (dataset_id,)).fetchone()
    if row is None:
        return None
    return {
        "id": row["id"], "name": row["name"], "source_kind": row["source_kind"], "source_ref": row["source_ref"],
        "created_by": row["created_by"], "created_at": row["created_at"],
        "counts": json.loads(row["counts_json"]), "errors": json.loads(row["errors_json"]),
        "run_meta": json.loads(row["run_meta_json"]) if row["run_meta_json"] else None,
        "synthetic": row["source_kind"] == "synthetic",
    }
