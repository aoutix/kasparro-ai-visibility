"""Visibility score vis-v1 (pure functions).

score = clip(100 * (0.40*P + 0.30*R + 0.15*Q + 0.15*C) - 30*N, 0, 100)

P presence        1 if Kasparro is mentioned (deterministic rule)
R recommendation  1 if presented as a suitable option (evidence-backed)
Q position        1/position if recommended and position observable; 0.5 if recommended but
                  position unknown (uncertainty flagged via position_known=False); else 0
C own_citation    1 if any supplied citation is on kasparro.com or a subdomain
N negative        1 if negatively characterised (penalty, applied after weighting)

Only `succeeded` results get a score; failed/skipped results have score None and are never
averaged in as zeros.
"""
from __future__ import annotations

from app.contracts import SCORING_VERSION

VERSION = SCORING_VERSION
WEIGHTS = {"presence": 0.40, "recommendation": 0.30, "position": 0.15, "own_citation": 0.15}
NEGATIVE_PENALTY = 30.0
UNKNOWN_POSITION_VALUE = 0.5


def compute_components(labels: dict, position: int | None, own_citation: bool) -> dict:
    mentioned = bool(labels.get("mentioned"))
    recommended = bool(labels.get("recommended"))
    negative = bool(labels.get("negative"))
    if recommended and position is not None and position >= 1:
        q, known = 1.0 / position, True
    elif recommended:
        q, known = UNKNOWN_POSITION_VALUE, False
    else:
        q, known = 0.0, False
    return {
        "presence": 1.0 if mentioned else 0.0,
        "recommendation": 1.0 if recommended else 0.0,
        "position": q,
        "own_citation": 1.0 if own_citation else 0.0,
        "negative": 1.0 if negative else 0.0,
        "position_known": known,
    }


def compute_score(components: dict) -> float:
    raw = 100.0 * sum(WEIGHTS[k] * float(components[k]) for k in WEIGHTS) - NEGATIVE_PENALTY * float(components["negative"])
    return round(min(100.0, max(0.0, raw)), 4)


def scoring_config() -> dict:
    return {"version": SCORING_VERSION, "weights": dict(WEIGHTS), "negative_penalty": NEGATIVE_PENALTY,
            "unknown_position_value": UNKNOWN_POSITION_VALUE, "scale": "0-100, clipped"}
