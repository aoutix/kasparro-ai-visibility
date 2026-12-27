"""Shared, versioned contracts between ingestion, analysis, storage, reports and evaluation.

Changing a model here is a contract change: bump the relevant *_VERSION constant.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

# ---- Versions (recorded on every analysis run and report) ---------------------------------
INPUT_CONTRACT_VERSION = "input-v1"
CLASSIFIER_PROMPT_VERSION = "classify-v3"
SYNTHESIS_PROMPT_VERSION = "synthesize-v1"
SCORING_VERSION = "vis-v1"
CATEGORY_VERSION = "cat-v2"
REPORT_SCHEMA_VERSION = "report-v1"

Engine = Literal["chatgpt", "gemini", "google_ai_mode"]
ExecutionMode = Literal["replay", "stub", "live", "local"]
SourceLocation = Literal["inline", "sources_panel", "unknown"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)


# ---- Canonical input records (after field-alias mapping in app/ingest.py) ------------------
class PromptRecord(_Strict):
    prompt_id: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=5000)
    raw: dict


class ResponseRecord(_Strict):
    response_id: str = Field(min_length=1, max_length=200)
    prompt_id: str = Field(min_length=1, max_length=200)
    engine: Engine
    answer_text: str | None = Field(default=None, max_length=200_000)
    answer_markdown: str | None = Field(default=None, max_length=200_000)
    model: str | None = None          # None == unknown. Never invent.
    captured_at: str | None = None
    raw: dict


class CitationRecord(_Strict):
    citation_id: str | None = None
    response_id: str = Field(min_length=1, max_length=200)
    url: str = Field(min_length=1, max_length=4000)
    title: str | None = None
    position: int | None = None
    source_location: SourceLocation = "unknown"
    published_at: str | None = None   # None == unknown. Never invent.
    raw: dict


# ---- LLM classification output (validated; anything else is 'malformed_output') ----------
class EvidenceSpan(_Strict):
    label: Literal["mentioned", "recommended", "negative", "position", "competitor"]
    quote: str = Field(min_length=3, max_length=400)   # must be VERBATIM in answer_text or answer_markdown


class ClassificationOutput(_Strict):
    kasparro_recommended: bool
    kasparro_negative: bool
    recommendation_position: int | None = Field(default=None, ge=1, le=50)
    competitors: list[str] = Field(default_factory=list, max_length=40)
    evidence: list[EvidenceSpan] = Field(default_factory=list, max_length=8)
    rationale: str = Field(default="", max_length=800)


# ---- Per-response result ------------------------------------------------------------------
class Labels(_Strict):
    absent: bool
    mentioned: bool
    recommended: bool
    negative: bool


class ScoreComponents(_Strict):
    """vis-v1. Each component in [0,1]; score = clip(100*(0.40*P + 0.30*R + 0.15*Q + 0.15*C) - 30*N, 0, 100)."""
    presence: float          # P: 1 if mentioned
    recommendation: float    # R: 1 if recommended
    position: float          # Q: 1/position if recommended & position known; 0.5 if recommended & unknown; else 0
    own_citation: float      # C: 1 if any supplied citation is on Kasparro's own domain
    negative: float          # N: 1 if negatively characterised
    position_known: bool     # uncertainty marker for Q


class ResponseResult(_Strict):
    run_id: str
    response_id: str
    status: Literal["succeeded", "failed", "skipped"]
    reason: str | None = None
    prompt_category: str | None = None
    labels: Labels | None = None
    position: int | None = None
    competitors: list[str] = Field(default_factory=list)
    citations: dict = Field(default_factory=dict)
    components: ScoreComponents | None = None
    score: float | None = None
    evidence: list[dict] = Field(default_factory=list)
    flags: list[str] = Field(default_factory=list)
    rule_labels: Labels | None = None
    trace: dict


# ---- Report content (what analysts edit and reviewers approve) ----------------------------
class EvidenceRef(_Strict):
    response_id: str
    quote: str = Field(min_length=3, max_length=600)   # verbatim from that response
    engine: str | None = None


class Diagnostic(_Strict):
    id: str = Field(pattern=r"^D\d+$")
    kind: Literal["win", "loss", "risk"]
    title: str = Field(min_length=3, max_length=200)
    pattern: str = Field(min_length=3, max_length=2000)            # what was recorded (with denominators)
    possible_explanation: str = Field(min_length=3, max_length=2000)
    evidence_to_test: str = Field(min_length=3, max_length=2000)   # what evidence would confirm/refute it
    metrics: dict = Field(default_factory=dict)
    evidence: list[EvidenceRef] = Field(min_length=1, max_length=10)


class Remedy(_Strict):
    id: str = Field(pattern=r"^R\d+$")
    priority: int = Field(ge=1, le=10)
    addresses: list[str] = Field(min_length=1)    # diagnostic ids
    problem: str = Field(min_length=3, max_length=2000)
    supporting_evidence: str = Field(min_length=3, max_length=2000)
    action: str = Field(min_length=3, max_length=2000)
    expected_benefit: str = Field(min_length=3, max_length=1000)
    effort: Literal["low", "medium", "high"]
    uncertainty: str = Field(min_length=3, max_length=1000)
    validation_step: str = Field(min_length=3, max_length=1000)


class ReportContent(_Strict):
    schema_version: Literal["report-v1"] = REPORT_SCHEMA_VERSION
    analysis_run_id: str
    dataset: dict                 # {"id","source_kind","synthetic":bool,"name"}
    execution: dict               # {"mode","provider","model","classifier_prompt_version","synthesis_prompt_version","scoring_version","category_version"}
    coverage: dict                # {"eligible","succeeded","failed","skipped","failures":[{"response_id","reason"}]}
    scores: dict                  # overall / by_engine / by_category / by_engine_category / same_prompt / competitors
    summary: str = Field(default="", max_length=5000)
    diagnostics: list[Diagnostic] = Field(max_length=10)
    remedies: list[Remedy] = Field(max_length=10)
    analyst_notes: str = Field(default="", max_length=10000)
    warnings: list[str] = Field(default_factory=list)   # e.g. "SYNTHETIC DATA — not findings about Kasparro"
