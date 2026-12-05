"""Pure reciprocal-rank fusion of already authorized, ordered chunk candidates."""

from collections.abc import Mapping, Sequence
import math


def rrf_merge(
    lexical: Sequence[dict], vector: Sequence[dict], *, k: int = 60, limit: int = 5,
    weights: tuple[float, float] = (1.0, 1.0),
) -> list[dict]:
    """Deduplicate each route before ranking, then merge by chunk identity.

    Scores use 1/(k + rank), starting at rank 1. Metadata comes from the
    first route containing the chunk; route_ranks makes both contributions
    visible. Input dictionaries are never changed. Ties use chunk_id.
    """
    if type(k) is not int or k <= 0:
        raise ValueError("rrf_invalid_k")
    if type(limit) is not int or limit < 0:
        raise ValueError("rrf_invalid_limit")
    if (not isinstance(weights, (tuple, list)) or len(weights) != 2 or any(type(w) not in (int, float) or not math.isfinite(w) or w <= 0 for w in weights)):
        raise ValueError("rrf_invalid_weights")
    merged: dict[str, dict] = {}
    for route_name, candidates, weight in (("lexical", lexical, weights[0]), ("vector", vector, weights[1])):
        seen: set[str] = set()
        for candidate in candidates:
            if not isinstance(candidate, Mapping):
                raise ValueError("rrf_invalid_candidate")
            chunk_id = candidate.get("chunk_id")
            if not isinstance(chunk_id, str) or not chunk_id:
                raise ValueError("rrf_invalid_candidate")
            if chunk_id in seen:
                continue
            seen.add(chunk_id)
            rank = len(seen)
            if chunk_id not in merged:
                merged[chunk_id] = {
                    **candidate, "rrf_score": 0.0,
                    "route_ranks": {"lexical": None, "vector": None},
                }
            entry = merged[chunk_id]
            entry["route_ranks"][route_name] = rank
            entry["rrf_score"] += weight / (k + rank)
    return sorted(merged.values(), key=lambda entry: (-entry["rrf_score"], entry["chunk_id"]))[:limit]
