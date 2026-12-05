"""Optional score selection after fixed-source verification, before context budget.

Scores are route-specific relevance hints, not calibrated answer probabilities.
The selector never changes ranking, manufactures a fallback or judges answerability.
"""
import math

from .errors import KnowledgeError

SCORE_FIELDS = {"fast": "score", "enhanced": "rerank_score"}


def parse_threshold(value, name):
    """Read a trusted optional setting; an empty value explicitly disables it."""
    if value is None or isinstance(value, str) and not value.strip():
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ValueError(f"{name} must be empty or a finite number")
    try:
        result = float(value)
    except (ValueError, OverflowError):
        raise ValueError(f"{name} must be empty or a finite number") from None
    if not math.isfinite(result):
        raise ValueError(f"{name} must be empty or a finite number")
    return result


def select_matches(matches, *, preset, threshold=None):
    """Return kept matches in original order plus an internal selection audit.

    None keeps every match. Enabled fast uses cosine score; enabled enhanced
    uses the final reranker score exclusively. No BM25 or RRF score threshold.
    """
    score_field = SCORE_FIELDS.get(preset)
    if threshold is not None:
        if (score_field is None or type(threshold) not in (int, float)
                or not math.isfinite(threshold)):
            raise KnowledgeError("INVALID_EVIDENCE_SELECTION", "证据筛选配置无效。", 500)
    original = list(matches)
    kept, dropped = [], []
    for match in original:
        if threshold is None:
            kept.append(match)
            continue
        score = match.get(score_field)
        if type(score) not in (int, float) or not math.isfinite(score):
            raise KnowledgeError("INVALID_EVIDENCE_SCORE", "证据相关性分数无效，无法应用筛选。", 500)
        (kept if score >= threshold else dropped).append(match)
    audit = {"enabled": threshold is not None, "preset": preset,
        "score_field": score_field, "threshold": threshold,
        "original_chunk_ids": [m["chunk_id"] for m in original],
        "kept_chunk_ids": [m["chunk_id"] for m in kept],
        "dropped_chunk_ids": [m["chunk_id"] for m in dropped]}
    return kept, audit
