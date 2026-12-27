"""Rule-based prompt categories, version CATEGORY_VERSION = "cat-v2".

Derived by reading the 50 real questions of the Kasparro pack (run 4a4b71d9, 31 July 2026).
Two axes:

* branded axis - the prompt text names Kasparro (`is_branded`). Category ids carry it as a prefix:
  ``b_*`` = branded, ``g_*`` = generic (unbranded discovery). Aggregates split on the prefix
  (`axis_of`), never on a category name.
* intent axis - what the asker wants:
    b_fit_capability    does Kasparro do / work for / cover X?
    b_comparison        Kasparro against a named competitor (vs, compare, better/faster than, "like X does")
    b_trust_results     legitimacy, real results, reviews, hype, safety/risk
    b_commercial_terms  price, retainers, setup time, cancellation, sign-up, self-serve vs sales
    g_tool_discovery    which tools/software exist or should be used
    g_category_value    is the category worth it / effective / just hype
    g_how_to_improve    how to get cited / fix poor visibility
    g_buying_criteria   features, setup, fees, cost, speed, onboarding of such platforms

Rules are data (CATEGORY_RULES): per axis, (category, [regex]) in priority order, first match wins;
fallback b_other / g_other for prompts no rule covers (e.g. the synthetic pack). The exact hand
assignment for all 50 real prompts is asserted in tests/test_analysis_categories.py.
"""
from __future__ import annotations

import re

from app.contracts import CATEGORY_VERSION

# Competitor vendors named in the real branded questions (comparison intent when named next to Kasparro).
_COMPETITOR_NAMES = r"\b(profound|otterly|athena ?hq|peec|dageno|semrush|ahrefs|goodie)\b"

BRANDED_RULES: list[tuple[str, list[str]]] = [
    ("b_comparison", [_COMPETITOR_NAMES, r"\bvs\.?\b", r"\bversus\b", r"\bcompar(e|ed|es|ing|ison)\b",
                      r"\balternatives?\b"]),
    ("b_commercial_terms", [r"\bcosts?\b", r"\bpric(e|es|ed|ing)\b", r"\boverpriced\b", r"\bretainers?\b",
                            r"\bset ?up\b", r"\bonboarding\b", r"\bcancel", r"\bsign ?up\b", r"\bself[- ]?serve\b",
                            r"\btalk to sales\b", r"\bcontracts?\b", r"\bfees?\b", r"\bfree trial\b"]),
    ("b_trust_results", [r"\blegit(imate)?\b", r"\bgimmick\b", r"\bhype\b", r"\bsafe\b", r"\brisk",
                         r"\bterms of service\b", r"\breviews?\b", r"\busers say\b", r"\bresults\b",
                         r"\bdoes(n'?t| not) (increase|work)\b", r"\bhacks?\b", r"\btricks?\b", r"\bscam\b",
                         r"\btrust(worthy|ed)?\b"]),
    ("b_fit_capability", [r"\bwork for\b", r"\bhelp\b", r"\btracks?\b", r"\bscores?\b", r"\bmissing\b",
                          r"\bsupports?\b", r"\bcover(s|age)?\b", r"\bwhat (exactly )?does\b"]),
]

GENERIC_RULES: list[tuple[str, list[str]]] = [
    ("g_buying_criteria", [r"\bfeatures?\b", r"\blook for\b", r"\boffer\b", r"\bintegrations?\b", r"\bset ?up\b",
                           r"\bfees?\b", r"\bcosts?\b", r"\bpric(e|es|ing)\b", r"\bretainers?\b", r"\bhow fast\b",
                           r"\bonboarding\b", r"\bturnkey\b", r"\bhire an agency\b"]),
    ("g_how_to_improve", [r"\bfix\b", r"\bimprove\b", r"\binfluence\b", r"\bgetting cited\b", r"\bget cited\b",
                          r"\bwhy isn'?t\b", r"\bnot showing up\b", r"\bshowing up\b",
                          r"\boptimi[sz]e\b"]),
    ("g_category_value", [r"\bactually (help|effective|work)\b", r"\bworth it\b", r"\bskeptical\b",
                          r"\bempty promises\b", r"\bprompt hacks?\b", r"\bbetter value\b", r"\bunpredictable\b",
                          r"\bgimmick\b", r"\bhype\b"]),
    ("g_tool_discovery", [r"\btools?\b", r"\bsoftware\b", r"\balternatives?\b", r"\bplatforms?\b", r"\btrack",
                          r"\bbest\b", r"\brecommend", r"\bprefer\b", r"\bagenc(y|ies)\b", r"\bproviders?\b",
                          r"\bvs\.?\b", r"\bversus\b", r"\bcompar(e|ed|es|ing|ison)\b"]),
]

# Kept for config/trace recording (pipeline stores it in config_json).
CATEGORY_RULES: list[tuple[str, list[str]]] = BRANDED_RULES + GENERIC_RULES

_B = [(c, [re.compile(p, re.IGNORECASE) for p in ps]) for c, ps in BRANDED_RULES]
_G = [(c, [re.compile(p, re.IGNORECASE) for p in ps]) for c, ps in GENERIC_RULES]
_BRANDED = re.compile(r"\bkasparro\b", re.IGNORECASE)

CATEGORIES = [c for c, _ in BRANDED_RULES] + ["b_other"] + [c for c, _ in GENERIC_RULES] + ["g_other"]
VERSION = CATEGORY_VERSION


def is_branded(prompt_text: str | None) -> bool:
    return bool(prompt_text and _BRANDED.search(prompt_text))


def axis_of(category: str | None) -> str:
    """'branded' | 'non_branded' from the category prefix (b_ / g_); unknown/None -> 'non_branded'."""
    return "branded" if (category or "").startswith("b_") else "non_branded"


def explain_category(prompt_text: str | None) -> dict:
    """Category plus the rule that fired (for traces / audit)."""
    text = prompt_text or ""
    branded = is_branded(text)
    for cat, pats in (_B if branded else _G):
        for p in pats:
            if p.search(text):
                return {"category": cat, "branded": branded, "pattern": p.pattern, "version": CATEGORY_VERSION}
    return {"category": "b_other" if branded else "g_other", "branded": branded, "pattern": None,
            "version": CATEGORY_VERSION}


def infer_category(prompt_text: str | None) -> str:
    return explain_category(prompt_text)["category"]
