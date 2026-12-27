"""Backend configuration, read once from environment variables (optionally a .env file).

Identity and permissions are derived ONLY from here. Nothing in a request body can
change who a caller is or what role they hold.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

VALID_MODES = ("replay", "stub", "live", "local")


def _load_dotenv(path: Path) -> None:
    """Minimal .env loader (no dependency). Existing env vars win."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip())


@dataclass(frozen=True)
class Identity:
    name: str
    role: str  # "analyst" | "reviewer"


@dataclass
class Settings:
    database_path: str
    tokens: dict[str, Identity]
    data_roots: list[Path]
    llm_mode: str
    replay_dir: Path
    anthropic_api_key: str | None
    anthropic_model: str
    local_base_url: str
    local_model: str
    llm_timeout_s: float
    llm_max_retries: int
    llm_max_calls_per_run: int
    llm_max_output_tokens: int
    llm_max_input_chars: int
    approval_max_age_days: int = 30
    allow_dev_tokens: bool = False
    dev_tokens_in_use: bool = False
    extra: dict = field(default_factory=dict)


# Public placeholder tokens (also in .env.example). The server refuses to start with them unless ALLOW_DEV_TOKENS=true.
DEV_TOKENS = ("analyst-dev-token-change-me", "reviewer-dev-token-change-me")


def _resolve(p: str) -> Path:
    path = Path(p)
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return path.resolve()


def load_settings(env: dict[str, str] | None = None) -> Settings:
    if env is None:
        _load_dotenv(PROJECT_ROOT / ".env")
        env = dict(os.environ)
    g = env.get
    mode = g("LLM_MODE", "replay").strip().lower()
    if mode not in VALID_MODES:
        raise ValueError(f"LLM_MODE must be one of {VALID_MODES}, got {mode!r}")
    tokens: dict[str, Identity] = {}
    a_tok, r_tok = g("ANALYST_TOKEN", DEV_TOKENS[0]), g("REVIEWER_TOKEN", DEV_TOKENS[1])
    if a_tok == r_tok:
        raise ValueError("ANALYST_TOKEN and REVIEWER_TOKEN must differ")
    tokens[a_tok] = Identity(g("ANALYST_NAME", "analyst@local"), "analyst")
    tokens[r_tok] = Identity(g("REVIEWER_NAME", "reviewer@local"), "reviewer")
    return Settings(
        database_path=str(_resolve(g("DATABASE_PATH", "./kasparro.db"))) if g("DATABASE_PATH", "") != ":memory:" else ":memory:",
        tokens=tokens,
        data_roots=[_resolve(p.strip()) for p in g("DATA_ROOTS", "./pack,./data_synthetic,./fixtures").split(",") if p.strip()],
        llm_mode=mode,
        replay_dir=_resolve(g("REPLAY_DIR", "./replay")),
        anthropic_api_key=g("ANTHROPIC_API_KEY") or None,
        anthropic_model=g("ANTHROPIC_MODEL", "claude-haiku-5-5"),
        local_base_url=g("LOCAL_BASE_URL", "http://localhost:11434/v1"),
        local_model=g("LOCAL_MODEL", "qwen2.5:14b-instruct"),
        llm_timeout_s=float(g("LLM_TIMEOUT_S", "30")),
        llm_max_retries=int(g("LLM_MAX_RETRIES", "2")),
        llm_max_calls_per_run=int(g("LLM_MAX_CALLS_PER_RUN", "400")),
        llm_max_output_tokens=int(g("LLM_MAX_OUTPUT_TOKENS", "800")),
        llm_max_input_chars=int(g("LLM_MAX_INPUT_CHARS", "12000")),
        approval_max_age_days=int(g("APPROVAL_MAX_AGE_DAYS", "30")),
        allow_dev_tokens=g("ALLOW_DEV_TOKENS", "false").strip().lower() in ("1", "true", "yes"),
        dev_tokens_in_use=bool({a_tok, r_tok} & set(DEV_TOKENS)),
    )
