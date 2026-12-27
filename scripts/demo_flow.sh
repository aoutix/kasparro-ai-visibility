#!/usr/bin/env bash
# Walk-through of the review workflow against a running server:
#   import pack > analyse > report > wrong-role / missing-token / missing If-Match / stale If-Match denials
#   > submit > reject > export blocked > edit (v2) > submit > approve > export > edit-after-approval (v3)
#   > latest export refused > explicit ?version=2 export (labelled superseded_by).
# PATCH and submit send If-Match with the etag from GET /reports/{id} (optimistic concurrency).
# Start the server first:  .venv/bin/uvicorn app.main:app --port 8000
# Usage: scripts/demo_flow.sh [base_url]   (tokens read from .env, else the dev defaults)
set -euo pipefail
cd "$(dirname "$0")/.."
BASE="${1:-http://127.0.0.1:8000}"
# Pretty-printer: the project venv when there is one, else whatever python3 is on PATH (CI).
if [ -n "${PYTHON:-}" ]; then PY="$PYTHON"
elif [ -x .venv/bin/python ]; then PY=.venv/bin/python
else PY="$(command -v python3)"; fi
envval() { [ -f .env ] && grep -E "^$1=" .env | tail -1 | cut -d= -f2- || true; }
AT="${ANALYST_TOKEN:-$(envval ANALYST_TOKEN)}";  AT="${AT:-analyst-dev-token-change-me}"
RT="${REVIEWER_TOKEN:-$(envval REVIEWER_TOKEN)}"; RT="${RT:-reviewer-dev-token-change-me}"
MODE="${DEMO_MODE:-}"   # optional: replay|stub; empty = server's configured LLM_MODE
OUT="$(mktemp)"; trap 'rm -f "$OUT"' EXIT

# call <label> <expected_status> <token> <method> <path> [json_body] [if_match]
call() {
  local label="$1" expect="$2" token="$3" method="$4" path="$5" body="${6:-}" ifm="${7:-}"
  local args=(-s -o "$OUT" -w '%{http_code}' -X "$method" "$BASE$path" -H "Content-Type: application/json")
  [ -n "$token" ] && args+=(-H "Authorization: Bearer $token")
  [ -n "$ifm" ] && args+=(-H "If-Match: $ifm")
  [ -n "$body" ] && args+=(--data "$body")
  local code; code="$(curl "${args[@]}")"
  local mark="ok"; [ "$code" = "$expect" ] || mark="UNEXPECTED (wanted $expect)"
  printf '\n=== %s\n--> %s %s  HTTP %s  [%s]\n' "$label" "$method" "$path" "$code" "$mark"
  "$PY" -m json.tool < "$OUT" | head -n "${DEMO_LINES:-25}" || cat "$OUT"
}
field() { "$PY" -c "import json,sys; d=json.load(open('$OUT')); print(eval(sys.argv[1]))" "$1"; }

call "Health" 200 "" GET /health
# PACK defaults to the real pack at ./pack when present, else the controlled synthetic fixture (stub mode).
if [ -z "${PACK:-}" ]; then if [ -f pack/data/responses.jsonl ]; then PACK=pack; else PACK=data_synthetic; fi; fi
if [ "$PACK" = "data_synthetic" ]; then KIND=synthetic; MODE="${MODE:-stub}"; else KIND=real_pack; fi
call "Analyst imports the pack ($PACK)" 201 "$AT" POST /datasets \
  "{\"name\":\"demo $PACK\",\"source_kind\":\"$KIND\",\"pack_path\":\"$PACK\"}"
DS="$(field 'd["id"]')"
if [ -n "$MODE" ]; then ABODY="{\"dataset_id\":\"$DS\",\"mode\":\"$MODE\"}"; else ABODY="{\"dataset_id\":\"$DS\"}"; fi
call "Analyst runs analysis" 201 "$AT" POST /analyses "$ABODY"
RUN="$(field 'd.get("id") or d.get("run_id")')"
call "Run status" 200 "$RT" GET "/analyses/$RUN"
call "Failed/skipped results are visible" 200 "$AT" GET "/analyses/$RUN/results?status=failed&limit=3"
call "Analyst creates report (v1 draft)" 201 "$AT" POST /reports "{\"analysis_run_id\":\"$RUN\"}"
REP="$(field 'd["id"]')"
# current etag of the report, read as a client would before PATCH/submit
etag() { curl -s "$BASE/reports/$REP" -H "Authorization: Bearer $AT" | "$PY" -c 'import json,sys; print(json.load(sys.stdin)["etag"])'; }

call "DENIED: reviewer tries to edit" 403 "$RT" PATCH "/reports/$REP" '{"summary":"reviewer edit"}'
call "DENIED: body claims role=reviewer" 422 "$AT" PATCH "/reports/$REP" '{"summary":"x","role":"reviewer"}'
call "DENIED: no token" 401 "" POST "/reports/$REP/submit"
call "DENIED: edit without If-Match" 428 "$AT" PATCH "/reports/$REP" '{"analyst_notes":"no precondition"}'
SEEN="$(etag)"
call "Analyst edits draft v1" 200 "$AT" PATCH "/reports/$REP" '{"analyst_notes":"Demo: first draft."}' "$SEEN"
call "CONFLICT: second edit with the stale etag" 412 "$AT" PATCH "/reports/$REP" '{"analyst_notes":"overwrite?"}' "$SEEN"
call "Analyst submits v1 (frozen)" 200 "$AT" POST "/reports/$REP/submit" "" "$(etag)"
call "DENIED: analyst tries to approve" 403 "$AT" POST "/reports/$REP/decision" \
  '{"version":1,"decision":"approve","comment":"self-approval"}'
call "Reviewer rejects v1" 200 "$RT" POST "/reports/$REP/decision" \
  '{"version":1,"decision":"reject","comment":"State the coverage and the replay mode in the summary."}'
call "BLOCKED: export after rejection" 409 "$AT" GET "/reports/$REP/export"

call "Analyst edits -> v2 draft" 200 "$AT" PATCH "/reports/$REP" \
  '{"analyst_notes":"Demo: reviewer feedback addressed (coverage and execution mode stated)."}' "$(etag)"
call "Analyst submits v2" 200 "$AT" POST "/reports/$REP/submit" "" "$(etag)"
call "Reviewer approves v2" 200 "$RT" POST "/reports/$REP/decision" \
  '{"version":2,"decision":"approve","comment":"Coverage and mode stated; evidence checks pass."}'
call "Export latest (v2 approved)" 200 "$AT" GET "/reports/$REP/export"

call "Edit after approval -> v3 draft" 200 "$AT" PATCH "/reports/$REP" '{"analyst_notes":"Post-approval tweak."}' "$(etag)"
call "BLOCKED: export latest (v3 unreviewed)" 409 "$AT" GET "/reports/$REP/export"
call "Export explicit ?version=2 (superseded_by=3)" 200 "$RT" GET "/reports/$REP/export?version=2"
printf '\nsuperseded_by = %s\n' "$(field 'd["superseded_by"]')"
