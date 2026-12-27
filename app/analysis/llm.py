"""Model access behind one interface.

    adapter = make_adapter(settings, mode)             # replay | stub | live | local
    result  = adapter.complete(task=..., key=..., system=..., user=...)   -> LLMResult
    errors  -> LLMError(code)  code in {"timeout","provider_error","replay_miss","budget_exceeded","empty_output"}

* ReplayAdapter  - keyless; reads replay/<namespace>/<sha256(key)[:32]>.json. A missing file is a
                   `replay_miss` (never a silent fallback). A file may hold {"error": "<code>"} to replay a failure.
* StubAdapter    - keyless, deterministic, no network; rule heuristics that copy exact quotes, plus fault
                   injection ({key_substring: "timeout"|"malformed"|"empty"|"provider_error"} or env
                   STUB_FAULTS="id1:timeout,id2:malformed").
* AnthropicAdapter (live)  - Messages API over httpx; bounded retries with exponential backoff.
* OpenAICompatAdapter (local) - POST {LOCAL_BASE_URL}/chat/completions (Ollama, llama.cpp, vLLM ...).

Every adapter enforces the per-run CallBudget and the input-size cap, and labels each result with
mode/provider/model/latency/attempts/tokens. The API key is only ever placed in a request header;
it is never logged or written to traces.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import httpx

ERROR_CODES = {"timeout", "provider_error", "replay_miss", "budget_exceeded", "empty_output"}


class LLMError(Exception):
    def __init__(self, code: str, message: str = "", *, attempts: int = 0):
        if code not in ERROR_CODES:
            code = "provider_error"
        super().__init__(f"{code}: {message}" if message else code)
        self.code = code
        self.message = message
        self.attempts = attempts


@dataclass
class LLMResult:
    text: str
    mode: str
    provider: str
    model: str | None
    latency_ms: int = 0
    input_tokens: int | None = None
    output_tokens: int | None = None
    attempts: int = 1
    truncated: bool = False
    extra: dict = field(default_factory=dict)

    def trace(self) -> dict:
        return {"execution_mode": self.mode, "provider": self.provider, "model": self.model,
                "latency_ms": self.latency_ms, "input_tokens": self.input_tokens,
                "output_tokens": self.output_tokens, "attempts": self.attempts,
                "input_truncated": self.truncated, **self.extra}


class CallBudget:
    """Per-run cap on model calls. `take()` raises LLMError('budget_exceeded') once exhausted."""

    def __init__(self, max_calls: int):
        self.max_calls = int(max_calls)
        self.used = 0

    def take(self) -> None:
        if self.used >= self.max_calls:
            raise LLMError("budget_exceeded", f"run budget of {self.max_calls} model calls exhausted")
        self.used += 1


def replay_filename(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:32] + ".json"


class LLMAdapter:
    mode = "base"
    provider = "none"
    model: str | None = None

    def __init__(self, settings, budget: CallBudget | None = None):
        self.settings = settings
        self.budget = budget or CallBudget(settings.llm_max_calls_per_run)
        self.max_input_chars = settings.llm_max_input_chars

    def _cap(self, user: str) -> tuple[str, bool]:
        if len(user) > self.max_input_chars:
            return user[: self.max_input_chars], True
        return user, False

    def complete(self, *, task: str, key: str, system: str, user: str) -> LLMResult:
        self.budget.take()
        user, truncated = self._cap(user)
        t0 = time.monotonic()
        res = self._complete(task=task, key=key, system=system, user=user)
        if not res.latency_ms:
            res.latency_ms = int((time.monotonic() - t0) * 1000)
        res.truncated = res.truncated or truncated
        if res.text is None or not str(res.text).strip():
            raise LLMError("empty_output", "model returned no text", attempts=res.attempts)
        return res

    def _complete(self, *, task: str, key: str, system: str, user: str) -> LLMResult:  # pragma: no cover
        raise NotImplementedError

    def describe(self) -> dict:
        return {"mode": self.mode, "provider": self.provider, "model": self.model}


# ------------------------------------------------------------------------------------ replay
class ReplayAdapter(LLMAdapter):
    mode = "replay"
    provider = "replay"

    def __init__(self, settings, namespace: str = "real_qwen14b", budget: CallBudget | None = None):
        super().__init__(settings, budget)
        self.namespace = namespace
        self.dir = Path(settings.replay_dir) / namespace
        self.model = None

    def path_for(self, key: str) -> Path:
        return self.dir / replay_filename(key)

    def _complete(self, *, task, key, system, user) -> LLMResult:
        p = self.path_for(key)
        if not p.exists():
            raise LLMError("replay_miss", f"no replay recording for key {key!r} in namespace {self.namespace!r}")
        try:
            rec = json.loads(p.read_text())
        except (OSError, ValueError) as e:
            raise LLMError("replay_miss", f"unreadable replay file {p.name}: {type(e).__name__}")
        if rec.get("key") not in (None, key):
            raise LLMError("replay_miss", f"replay file {p.name} belongs to another key")
        extra = {"recorded_mode": rec.get("recorded_mode"), "recorded_provider": rec.get("recorded_provider"),
                 "recorded_model": rec.get("recorded_model"), "recorded_at": rec.get("recorded_at"),
                 "replay_file": f"{self.namespace}/{p.name}"}
        if rec.get("error"):
            err = LLMError(rec["error"], "replayed recorded failure")
            err.extra = extra
            raise err
        return LLMResult(text=rec.get("text") or "", mode="replay", provider=f"replay:{rec.get('recorded_provider')}",
                         model=rec.get("recorded_model"), latency_ms=0,
                         input_tokens=rec.get("input_tokens"), output_tokens=rec.get("output_tokens"),
                         attempts=1, extra=extra)


# ------------------------------------------------------------------------------------ stub
def parse_faults(spec: str | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in (spec or "").split(","):
        part = part.strip()
        if not part or ":" not in part:
            continue
        k, _, v = part.rpartition(":")
        out[k.strip()] = v.strip()
    return out


_ANSWER_RE = re.compile(r"<answer>\n?(.*?)\n?</answer>", re.DOTALL)


class StubAdapter(LLMAdapter):
    """Deterministic offline model. Classification = rule heuristics with exact quotes copied from the
    answer and suspected injection lines ignored. Not a model-quality signal."""
    mode = "stub"
    provider = "stub"
    model = "stub-rules-v1"

    def __init__(self, settings, faults: dict[str, str] | None = None, budget: CallBudget | None = None):
        super().__init__(settings, budget)
        self.faults = dict(parse_faults(os.environ.get("STUB_FAULTS")))
        self.faults.update(faults or {})

    def _fault_for(self, key: str) -> str | None:
        for sub, kind in self.faults.items():
            if sub and sub in key:
                return kind
        return None

    def _complete(self, *, task, key, system, user) -> LLMResult:
        fault = self._fault_for(key)
        if fault == "timeout":
            raise LLMError("timeout", "stub fault injection: timeout", attempts=1 + self.settings.llm_max_retries)
        if fault == "provider_error":
            raise LLMError("provider_error", "stub fault injection: provider error")
        if fault == "empty":
            return LLMResult(text="", mode="stub", provider=self.provider, model=self.model)
        if fault == "malformed":
            return LLMResult(text='Sure! Here is the classification: {"kasparro_recommended": tru',
                             mode="stub", provider=self.provider, model=self.model)
        if task == "classify":
            text = self._classify(user)
        else:
            raise LLMError("provider_error", f"stub adapter does not implement task {task!r}")
        return LLMResult(text=text, mode="stub", provider=self.provider, model=self.model,
                         input_tokens=None, output_tokens=None)

    @staticmethod
    def _classify(user: str) -> str:
        from app.analysis import rules

        m = _ANSWER_RE.search(user)
        answer = m.group(1) if m else ""
        skip = rules.injection_lines(answer)
        r = rules.rule_classify(None, answer, [], skip_spans=skip)
        evidence = [e for e in r["evidence"] if e["label"] in ("recommended", "negative")]
        comps = [c for c in r["competitors"]
                 if not any(a <= answer.find(c) < b for a, b in skip)][:40]
        for c in comps:
            if len(c) >= 3 and len(evidence) < 8:
                evidence.append({"label": "competitor", "quote": c})
        out = {
            "kasparro_recommended": r["labels"]["recommended"],
            "kasparro_negative": r["labels"]["negative"],
            "recommendation_position": r["position"],
            "competitors": comps,
            "evidence": [{"label": e["label"], "quote": e["quote"][:400]} for e in evidence[:8]],
            "rationale": "stub: deterministic rule heuristics (not a model judgement)",
        }
        return json.dumps(out)


# ------------------------------------------------------------------------------------ http base
class _HTTPAdapter(LLMAdapter):
    def __init__(self, settings, budget=None, transport: httpx.BaseTransport | None = None, sleep=time.sleep):
        super().__init__(settings, budget)
        self.timeout = settings.llm_timeout_s
        self.max_retries = settings.llm_max_retries
        self.max_tokens = settings.llm_max_output_tokens
        self._client = httpx.Client(timeout=self.timeout, transport=transport)
        self._sleep = sleep

    def _post_with_retries(self, url: str, headers: dict, payload: dict) -> tuple[dict, int]:
        attempts = 0
        last_code, last_msg = "provider_error", ""
        while attempts <= self.max_retries:
            attempts += 1
            retry_after = None
            try:
                resp = self._client.post(url, headers=headers, json=payload)
            except httpx.TimeoutException:
                last_code, last_msg = "timeout", f"request timed out after {self.timeout}s"
            except httpx.HTTPError as e:
                last_code, last_msg = "provider_error", f"transport error {type(e).__name__}"
            else:
                if resp.status_code == 200:
                    try:
                        return resp.json(), attempts
                    except ValueError:
                        raise LLMError("provider_error", "non-JSON response body", attempts=attempts)
                last_code, last_msg = "provider_error", f"HTTP {resp.status_code}"
                if resp.status_code != 429 and resp.status_code < 500:
                    # 4xx other than 429 will not get better on retry (bad request, auth, ...)
                    raise LLMError("provider_error", f"HTTP {resp.status_code}: {resp.text[:200]}", attempts=attempts)
                try:
                    retry_after = float(resp.headers.get("retry-after", ""))
                except ValueError:
                    retry_after = None
            if attempts <= self.max_retries:
                delay = min(8.0, 0.5 * (2 ** (attempts - 1)))
                if retry_after is not None:
                    delay = min(max(delay, retry_after), 20.0)
                self._sleep(delay)
        raise LLMError(last_code, last_msg, attempts=attempts)


class AnthropicAdapter(_HTTPAdapter):
    mode = "live"
    provider = "anthropic"
    URL = "https://api.anthropic.com/v1/messages"

    def __init__(self, settings, budget=None, transport=None, sleep=time.sleep):
        if not settings.anthropic_api_key:
            raise LLMError("provider_error", "LLM_MODE=live requires ANTHROPIC_API_KEY; refusing to fall back to stub")
        super().__init__(settings, budget, transport, sleep)
        self.model = settings.anthropic_model

    def _complete(self, *, task, key, system, user) -> LLMResult:
        headers = {"x-api-key": self.settings.anthropic_api_key, "anthropic-version": "2023-06-01",
                   "content-type": "application/json"}
        payload = {"model": self.model, "max_tokens": self.max_tokens, "temperature": 0,
                   "system": system, "messages": [{"role": "user", "content": user}]}
        t0 = time.monotonic()
        data, attempts = self._post_with_retries(self.URL, headers, payload)
        text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
        usage = data.get("usage") or {}
        return LLMResult(text=text, mode="live", provider=self.provider, model=data.get("model") or self.model,
                         latency_ms=int((time.monotonic() - t0) * 1000),
                         input_tokens=usage.get("input_tokens"), output_tokens=usage.get("output_tokens"),
                         attempts=attempts, extra={"stop_reason": data.get("stop_reason")})


class OpenAICompatAdapter(_HTTPAdapter):
    mode = "local"
    provider = "openai_compat"

    def __init__(self, settings, budget=None, transport=None, sleep=time.sleep):
        super().__init__(settings, budget, transport, sleep)
        self.model = settings.local_model
        self.base_url = settings.local_base_url.rstrip("/")

    def _complete(self, *, task, key, system, user) -> LLMResult:
        headers = {"content-type": "application/json"}
        if os.environ.get("LOCAL_API_KEY"):
            headers["authorization"] = f"Bearer {os.environ['LOCAL_API_KEY']}"
        payload = {"model": self.model, "temperature": 0, "max_tokens": self.max_tokens,
                   "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        t0 = time.monotonic()
        data, attempts = self._post_with_retries(f"{self.base_url}/chat/completions", headers, payload)
        try:
            text = data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError):
            raise LLMError("provider_error", "unexpected chat/completions response shape", attempts=attempts)
        usage = data.get("usage") or {}
        return LLMResult(text=text, mode="local", provider=self.provider, model=data.get("model") or self.model,
                         latency_ms=int((time.monotonic() - t0) * 1000),
                         input_tokens=usage.get("prompt_tokens"), output_tokens=usage.get("completion_tokens"),
                         attempts=attempts)


# ------------------------------------------------------------------------------------ recording
class RecordingAdapter(LLMAdapter):
    """Wraps another adapter and writes every successful (or failed) call as a replay file."""

    def __init__(self, inner: LLMAdapter, out_dir: Path):
        self.inner = inner
        self.settings = inner.settings
        self.budget = inner.budget
        self.max_input_chars = inner.max_input_chars
        self.out_dir = Path(out_dir)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.mode, self.provider, self.model = inner.mode, inner.provider, inner.model
        self.written = 0

    def complete(self, *, task, key, system, user) -> LLMResult:
        rec = {"key": key, "task": task, "recorded_mode": self.inner.mode, "recorded_provider": self.inner.provider,
               "recorded_model": self.inner.model,
               "recorded_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
        try:
            res = self.inner.complete(task=task, key=key, system=system, user=user)
        except LLMError as e:
            rec["error"] = e.code
            self._write(key, rec)
            raise
        rec.update({"text": res.text, "input_tokens": res.input_tokens, "output_tokens": res.output_tokens,
                    "recorded_model": res.model})
        self._write(key, rec)
        return res

    def _write(self, key: str, rec: dict) -> None:
        (self.out_dir / replay_filename(key)).write_text(json.dumps(rec, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
        self.written += 1


# ------------------------------------------------------------------------------------ factory
def make_adapter(settings, mode: str | None = None, *, namespace: str | None = None,
                 faults: dict[str, str] | None = None, budget: CallBudget | None = None) -> LLMAdapter:
    mode = (mode or settings.llm_mode or "replay").lower()
    if mode == "replay":
        ns = namespace or (settings.extra or {}).get("replay_namespace") or os.environ.get("REPLAY_NAMESPACE", "real_qwen14b")
        return ReplayAdapter(settings, namespace=ns, budget=budget)
    if mode == "stub":
        return StubAdapter(settings, faults=faults, budget=budget)
    if mode == "live":
        return AnthropicAdapter(settings, budget=budget)
    if mode == "local":
        return OpenAICompatAdapter(settings, budget=budget)
    raise ValueError(f"unknown LLM mode {mode!r}")
