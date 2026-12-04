"""Fixed finite rankings and original-fact metrics; no provider or database calls."""
import math
import statistics
if __package__:
    from . import evaluate_hybrid as evaluator
else:
    import evaluate_hybrid as evaluator


VARIANTS = {"rrf_equal_k60": (1, 1, 60), "rrf_vector4_k60": (1, 4, 60), "rrf_equal_k10": (1, 1, 10)}


def true_cosine(left, right):
    if len(left) != len(right) or not left:
        raise ValueError("experiment_vector_dimension_mismatch")
    # Scale before norm/dot to avoid overflow and do not assume unit vectors.
    a, b = max(map(abs, left)), max(map(abs, right))
    if not a or not b:
        raise ValueError("experiment_invalid_vector")
    x, y = [v/a for v in left], [v/b for v in right]
    return sum(u*v for u, v in zip(x, y)) / math.sqrt(sum(u*u for u in x) * sum(v*v for v in y))


def merge(lexical_hits, vector_hits, weights=(1, 1, 60)):
    wl, wv, k = weights
    merged = {}
    for route, hits, weight in (("lexical", lexical_hits, wl), ("vector", vector_hits, wv)):
        seen = set()
        for hit in hits:
            identity = hit["chunk_id"]
            if identity in seen:
                continue
            seen.add(identity)
            rank = len(seen)
            item = merged.setdefault(identity, {**hit, "rrf_score": 0.0,
                "route_ranks": {"lexical": None, "vector": None}, "route_scores": {"lexical": None, "vector": None}})
            item["route_ranks"][route], item["route_scores"][route] = rank, hit["score"]
            item["rrf_score"] += weight/(k+rank)
    return sorted(merged.values(), key=lambda x: (-x["rrf_score"], x["chunk_id"]))


def evidence(question, hits, aliases, eligible_sources):
    ranks, parsed, eligible = [], [], []
    for group in question["necessary_fact_groups"]:
        refs = group["alternatives"]
        usable = [r for r in refs if r["source_id"] in eligible_sources]
        eligible.append(bool(usable))
        parsed.append(any(r.get("projection_status") != "PARSE_GAP" for r in usable))
        ranks.append(next((rank for rank, hit in enumerate(hits, 1)
            if any(evaluator.supported(hit, aliases[hit["file_id"]], ref) for ref in usable)), None))
    covered = sum(r is not None for r in ranks)
    denominator = sum(eligible)
    parsed_denominator = sum(parsed)
    first = min((r for r in ranks if r is not None), default=None)
    return {"group_ranks": ranks, "covered_groups": covered, "original_eligible_groups": denominator,
            "parsed_eligible_groups": parsed_denominator,
            "original_coverage": covered/denominator if denominator else None,
            "parsed_coverage": covered/parsed_denominator if parsed_denominator else None,
            "hit": int(first is not None) if denominator else None, "mrr": 1/first if first else (0 if denominator else None),
            "complete": all(r is not None for r in ranks) if ranks else None}


def carrier_upper_bound(question, hits, aliases, eligible_sources, limit=5):
    """Exact small fact-mask DP; repeated/overlapping chunks cannot add a fact twice."""
    groups = question["necessary_fact_groups"]
    masks = set()
    for hit in hits:
        mask = 0
        for i, group in enumerate(groups):
            if any(ref["source_id"] in eligible_sources and evaluator.supported(hit, aliases[hit["file_id"]], ref)
                   for ref in group["alternatives"]):
                mask |= 1 << i
        if mask:
            masks.add(mask)
    reachable = {0: 0}
    for mask in masks:
        for prior, count in list(reachable.items()):
            combined = prior | mask
            if count < limit and count+1 < reachable.get(combined, limit+1):
                reachable[combined] = count+1
    denominator = sum(any(r["source_id"] in eligible_sources for r in g["alternatives"]) for g in groups)
    best = max((mask.bit_count() for mask in reachable), default=0)
    return {"piece_limit": limit, "maximum_covered_groups": best, "original_eligible_groups": denominator,
            "maximum_original_coverage": best/denominator if denominator else None,
            "complete_original_facts_possible": any(mask.bit_count() == len(groups) for mask in reachable) if groups else None}


def replay(question, l20, v20, aliases, eligible_sources):
    union = merge(l20, v20)
    if len(union) > 40:
        raise ValueError("experiment_candidate_pool_exceeds_40")
    rankings = {"pg": l20, "vector": v20, **{name: merge(l20, v20, weights) for name, weights in VARIANTS.items()}}
    metrics = {name: evidence(question, hits[:5], aliases, eligible_sources) for name, hits in rankings.items()}
    baseline = metrics["vector"]
    deltas = {}
    for name, result in metrics.items():
        deltas[name] = {"gained_groups": [i for i, (a,b) in enumerate(zip(baseline["group_ranks"], result["group_ranks"])) if a is None and b is not None],
                       "lost_groups": [i for i, (a,b) in enumerate(zip(baseline["group_ranks"], result["group_ranks"])) if a is not None and b is None]}
    return {"L20": l20, "V20": v20, "union": union, "pool_size": len(union),
            "candidate_coverage": {"lexical": evidence(question, l20, aliases, eligible_sources),
                                   "vector": evidence(question, v20, aliases, eligible_sources),
                                   "union": evidence(question, union, aliases, eligible_sources)},
            "rankings": rankings, "metrics_at_5": metrics, "versus_vector": deltas}


def summarize(rows):
    variants = sorted({name for row in rows for name in row.get("metrics_at_5", {})})
    summary = {}
    for variant in variants:
        answered = [r for r in rows if r["answerable"] and variant in r.get("metrics_at_5", {})]
        metrics = [r["metrics_at_5"][variant] for r in answered]
        def mean(key):
            values = [m[key] for m in metrics if m[key] is not None]
            return statistics.mean(values) if values else None
        summary[variant] = {"question_count": len(answered), "evaluated_rows": sum(variant in r.get("metrics_at_5", {}) for r in rows), "recall_at_5": mean("original_coverage"),
            "hit_at_5": mean("hit"), "mrr_at_5": mean("mrr"), "complete_count": sum(m["complete"] is True for m in metrics),
            "complete_rate": mean("complete"), "improved_ids": [r["id"] for r in answered if r.get("versus_vector", {}).get(variant, {}).get("gained_groups")],
            "regressed_ids": [r["id"] for r in answered if r.get("versus_vector", {}).get(variant, {}).get("lost_groups")]}
    base = summary.get("vector")
    for name, result in summary.items():
        result["development_rule_eligible"] = (bool(base) and name not in {"pg", "vector"}
            and result["question_count"] == base["question_count"] and result["evaluated_rows"] == len(rows)
            and result["recall_at_5"] is not None and base["recall_at_5"] is not None
            and ((result["recall_at_5"] >= base["recall_at_5"] and any(
                r["answerable"] and len(r["necessary_fact_groups"]) > 1
                and r["metrics_at_5"][name]["complete"] and not r["metrics_at_5"]["vector"]["complete"]
                for r in rows if name in r.get("metrics_at_5", {})))
                 or result["recall_at_5"]-base["recall_at_5"] >= 0.05))
    return summary


