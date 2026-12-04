"""Local answer-evaluation primitives; semantic judgments remain explicitly pending.

Use evaluate_question for authenticated fixed readback and deterministic context
reconstruction. score_result alone never invents readback or semantic success.
"""
import hashlib
import json
import math
import statistics

from noodlekb.access import OWNER
from noodlekb.qa import PROMPT_HASH
from noodlekb.qa_context import (CONTEXT_SCHEMA_VERSION, MAX_CONTEXT_REFERENCE_TOKENS,
                                 MAX_HIT_REFERENCE_TOKENS, build_context, context_profile_hash, counter_identity_for, reference_count)
from noodlekb.retrieval import _fragment_matches, _read_args

if __package__:
    from . import rag_eval_scopes as scopes
    from .evaluate_hybrid import supported, validate_question_scope
else:
    import rag_eval_scopes as scopes
    from evaluate_hybrid import supported, validate_question_scope


def configuration_for(service, *, mode="vector", allow_query_cloud=False, allow_generation_cloud=False, allow_rerank_cloud=False, expansion="none"):
    """Fingerprint actual service settings, without serializing credentials."""
    if expansion not in ("none", "adjacent"):
        raise ValueError("Context expansion must explicitly be none or adjacent")
    config = service.answer_client.config
    tokenizer = getattr(service.index_profile, "tokenizer", None)
    counter = getattr(service, "answer_token_counter", None) or (tokenizer.count if tokenizer is not None else reference_count)
    identity = counter_identity_for(counter)
    embedding = getattr(service, "embedding_client", None)
    reranker = getattr(service, "rerank_client", None)
    return {"mode": mode, "allow_query_cloud": allow_query_cloud,
            "allow_generation_cloud": allow_generation_cloud, "allow_rerank_cloud": allow_rerank_cloud,
            "rerank_policy_allowed": getattr(service, "allow_rerank_cloud", False),
            "rerank_profile_hash": reranker.config.profile_hash if reranker else None,
            "rerank_model": reranker.config.model if reranker else None,
            "index_profile_hash": service.index_profile.hash,
            "embedding_profile_hash": embedding.config.profile_hash if embedding else None,
            "answer_profile_hash": config.profile_hash, "answer_model": config.model,
            "expected_actual_model": getattr(service, "answer_evaluation_expected_model", config.model),
            "experiment": json.loads(json.dumps(getattr(service, "answer_evaluation_configuration", {}), allow_nan=False)),
            "prompt_hash": PROMPT_HASH,
            "context": {"max_reference_tokens": MAX_CONTEXT_REFERENCE_TOKENS, "counter_identity": identity,
                        "input_token_limit": config.input_token_limit, "max_output_tokens": config.max_output_tokens,
                        "context_schema_version": CONTEXT_SCHEMA_VERSION, "expansion": expansion,
                        "context_profile_hash": context_profile_hash(expansion, identity),
                        "max_hit_reference_tokens": MAX_HIT_REFERENCE_TOKENS}}


def wilson(successes, total):
    """95% Wilson interval for binary per-question outcomes, never macro recall."""
    if type(successes) is not int or type(total) is not int or not 0 <= successes <= total:
        raise ValueError("Invalid binary outcome counts")
    if not total:
        return None
    z, p = 1.959963984540054, successes / total
    denominator = 1 + z * z / total
    center = (p + z * z / (2 * total)) / denominator
    half = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / denominator
    return [max(0.0, center - half), min(1.0, center + half)]


def _coverage(question, hits, aliases, in_scope):
    groups = question["necessary_fact_groups"]
    ranks = [next((rank for rank, hit in enumerate(hits, 1)
                   if any(supported(hit, aliases[hit["file_id"]], ref) for ref in group["alternatives"])), None)
             for group in groups]
    count = sum(rank is not None for rank in ranks)
    eligible = sum(in_scope)
    first = min((rank for rank in ranks if rank is not None), default=None)
    return {"group_ranks": ranks, "covered_groups": count,
            "original_groups": len(groups), "in_scope_groups": eligible,
            "scope_recall": count / eligible if eligible else None,
            "original_recall": count / len(groups) if groups else None,
            "hit": int(first is not None) if eligible else None,
            "mrr": 1 / first if first else (0.0 if eligible else None),
            "all_groups_found": count == len(groups) if groups else None}


def _validate_candidate(hit, aliases, scope):
    if hit.get("file_id") not in aliases:
        raise ValueError("Answer evidence refers to an unknown frozen source")
    identity = tuple(hit.get(key) for key in scopes.IDENTITY)
    if any(not isinstance(value, str) or not value for value in identity):
        raise ValueError("Answer evidence lacks a fixed file, revision or view")
    if hit.get("read_args") != _read_args(*identity, hit["locator"]):
        raise ValueError("Answer evidence read arguments changed its fixed identity")
    if scope is not None:
        scopes.validate_hit(hit, scope)


def score_result(question, result, aliases, scope=None):
    """Score mechanical evidence coverage; no model or human semantic verdict.

    _evaluation is populated by evaluate_question after real readback. Without
    that audit, context coverage and successful readback remain unknown.
    """
    if scope is None:
        validate_question_scope(question, aliases.values())
        in_scope = [True] * len(question["necessary_fact_groups"])
    else:
        in_scope = scopes.audit_question(question, scope, set(aliases.values()))
    hits = result["retrieval"]["matches"]
    if not isinstance(hits, list) or len(hits) > 5:
        raise ValueError("Answer evaluation requires the actual final Top5")
    for hit in hits:
        _validate_candidate(hit, aliases, scope)
    citations = result["citations"]
    ids = [item["citation_id"] for item in citations]
    used = [citation_id for claim in result["claims"] for citation_id in claim["citation_ids"]]
    if len(ids) != len(set(ids)) or set(ids) != set(used):
        raise ValueError("Answer claim citation IDs are missing, unknown or duplicated")
    for citation in citations:
        _validate_candidate(citation, aliases, scope)
    audit = result.get("_evaluation")
    if audit is not None and audit.get("readback_ok") is not True:
        raise ValueError("Answer evaluation audit did not verify fixed readback")
    units = audit["context_units"] if audit is not None else None
    context_hits = None
    if units is not None:
        context_hits = []
        mapping = {}
        for unit in units:
            citation = unit["citation"]
            _validate_candidate(citation, aliases, scope)
            if citation["citation_id"] in mapping:
                raise ValueError("Duplicate context citation ID")
            mapping[citation["citation_id"]] = citation
            context_hits.append(citation | {"text": unit["text"]})
        if any(mapping.get(item["citation_id"]) != item for item in citations):
            raise ValueError("Answer citation differs from the actual model context")
    top5 = _coverage(question, hits, aliases, in_scope)
    context = _coverage(question, context_hits, aliases, in_scope) if context_hits is not None else None
    return {"id": question["id"], "category": question["category"],
            "scope_id": question.get("scope_id", "owner_all"), "answerable": question["answerable"],
            "question_sha256": hashlib.sha256(json.dumps(question, sort_keys=True, ensure_ascii=False).encode()).hexdigest(),
            "necessary_groups": len(in_scope), "in_scope_groups": sum(in_scope),
            "inaccessible_groups": len(in_scope) - sum(in_scope),
            "top5": top5, "context": context,
            "context_coverage_status": "verified_text" if context is not None else "pending_readback",
            "citation_ids_valid": True, "readback_ok": True if audit is not None else None,
            "citation_count": len(citations), "claim_count": len(result["claims"]),
            "evidence_gap_count": len(result["evidence_gaps"]),
            "insufficient_applicable": not question["answerable"],
            "semantic": {"status": "pending", "review_kind": None, "complete_correct": None,
                         "claims_supported": None, "insufficient_handling_correct": None},
            "generation": result.get("generation"), "rerank": result["retrieval"].get("rerank"),
            "usage": result.get("usage", "unknown"),
            "timing": result.get("timing", {}), "result": result}


def evaluate_question(service, question, aliases, scope=None, *, mode="vector",
                      allow_query_cloud=False, allow_generation_cloud=False, allow_rerank_cloud=False, expansion="none"):
    """Call shared QA, reconstruct exact context, and verify fixed reads.

    Exceptions propagate: authentication, storage and provider failures never
    become successful no-evidence answers. Fact groups are never removed.
    """
    if type(allow_rerank_cloud) is not bool or (allow_rerank_cloud and mode != "hybrid"):
        raise ValueError("Declared rerank evaluation requires hybrid mode and an explicit boolean permission")
    if scope is None:
        validate_question_scope(question, aliases.values())
    else:
        scopes.audit_question(question, scope, set(aliases.values()))
    actor, prefix = (scope.actor, scope.prefix) if scope is not None else (OWNER, None)
    settings = {"mode": mode, "allow_query_cloud": allow_query_cloud, "allow_generation_cloud": allow_generation_cloud,
                "allow_rerank_cloud": allow_rerank_cloud, "expansion": expansion}
    before = configuration_for(service, **settings)
    if allow_rerank_cloud and (before["rerank_policy_allowed"] is not True
            or not before["rerank_profile_hash"] or not before["rerank_model"]):
        raise ValueError("Declared rerank candidate is not configured or authorized by global policy")
    result = service.ask_knowledge(question["question"], prefix=prefix, actor=actor, mode=mode,
                                   allow_query_cloud=allow_query_cloud,
                                   allow_generation_cloud=allow_generation_cloud, allow_rerank_cloud=allow_rerank_cloud,
                                   expansion=expansion)
    rerank = result["retrieval"].get("rerank")
    if not allow_rerank_cloud and isinstance(rerank, dict) and (
            rerank.get("requested") is True or rerank.get("actual") is True):
        raise ValueError("Answer evaluation performed or requested reranking without its independent permission")
    if allow_rerank_cloud and (not isinstance(rerank, dict)
            or result["retrieval"].get("actual_mode") != "hybrid"
            or rerank.get("requested") is not True or rerank.get("actual") is not True
            or rerank.get("degraded_reason") is not None
            or rerank.get("profile_hash") != before["rerank_profile_hash"]
            or rerank.get("model") != before["rerank_model"] or rerank.get("rrf_k") != 10
            or type(rerank.get("pool_count")) is not int or not 1 <= rerank["pool_count"] <= 40):
        raise ValueError("Declared rerank candidate is unavailable or degraded; it is not a valid rerank evaluation")
    generation = result["generation"]
    if (configuration_for(service, **settings) != before
            or generation.get("profile_hash") != before["answer_profile_hash"]
            or generation.get("prompt_hash") != before["prompt_hash"]
            or generation.get("requested_model") != before["answer_model"]
            or generation.get("actual_model") not in (None, before["expected_actual_model"])):
        raise ValueError("Answer model, prompt or configuration changed during evaluation")
    context_policy = before["context"]
    if any(result["context"].get(key) != context_policy[key] for key in (
            "context_schema_version", "context_profile_hash", "expansion", "max_hit_reference_tokens")):
        raise ValueError("Answer returned an old or mismatched frozen context protocol")
    matches = result["retrieval"]["matches"]
    for hit in matches:
        _validate_candidate(hit, aliases, scope)
    tokenizer = getattr(service.index_profile, "tokenizer", None)
    counter = getattr(service, "answer_token_counter", None) or (tokenizer.count if tokenizer else reference_count)
    budget = result["context"]["budget_reference_tokens"]
    if type(budget) is not int or not 0 <= budget <= MAX_CONTEXT_REFERENCE_TOKENS:
        raise ValueError("Answer context budget is invalid")
    rebuilt = build_context(service, matches, actor, counter, budget, expansion=expansion,
                            counter_identity=context_policy["counter_identity"])
    if any(result["context"].get(key) != value for key, value in rebuilt["audit"].items()):
        raise ValueError("Answer model context differs from deterministic fixed readback")
    for unit in rebuilt["units"]:
        citation = unit["citation"]
        _validate_candidate(citation, aliases, scope)
        document = service.read_revision(**citation["read_args"], actor=actor)
        if (any(document.get(key) != citation[key] for key in scopes.IDENTITY)
                or not _fragment_matches(document, citation["locator"], unit["text"])):
            raise ValueError("Answer context citation cannot be reconstructed from its fixed revision")
    audited = result | {"_evaluation": {"readback_ok": True, "context_units": rebuilt["units"]}}
    return score_result(question, audited, aliases, scope)


def _binary(values):
    reviewed = [value for value in values if type(value) is bool]
    successes = sum(reviewed)
    return {"successes": successes, "reviewed": len(reviewed), "pending": len(values) - len(reviewed),
            "rate": successes / len(reviewed) if reviewed else None, "wilson95": wilson(successes, len(reviewed))}


def _summary(rows):
    valid = [row for row in rows if not row.get("error")]
    answerable = [row for row in valid if row["answerable"]]
    insufficient = [row for row in valid if not row["answerable"]]
    def mean(layer, key):
        values = [row[layer][key] for row in answerable if row.get(layer) is not None and row[layer][key] is not None]
        return statistics.mean(values) if values else None
    failed = len(rows) - len(valid)
    kinds = {row["semantic"].get("review_kind") for row in valid}
    if failed:
        quality = "failed_evaluation"
    elif not valid or any(row["semantic"]["status"] == "pending" for row in valid):
        quality = "pending_semantic_review"
    elif kinds == {"independent_ai"}:
        quality = "model_assisted_only"
    elif kinds == {"human"}:
        quality = "human_reviewed"
    elif kinds <= {"human", "independent_ai"}:
        quality = "mixed_human_and_model_review"
    else:
        quality = "pending_semantic_review"
    return {"requested_count": len(rows), "completed_count": len(valid), "failed_count": failed,
            "answerable_count": len(answerable), "insufficient_count": len(insufficient),
            "complete": bool(rows) and failed == 0,
            "top5_recall": mean("top5", "original_recall"), "context_recall": mean("context", "original_recall"),
            "top5_complete": _binary([row["top5"]["all_groups_found"] for row in answerable]),
            "context_complete": _binary([row["context"]["all_groups_found"] if row.get("context") else None for row in answerable]),
            "readback": _binary([row["readback_ok"] for row in valid]),
            "complete_correct": _binary([row["semantic"].get("complete_correct") for row in answerable]),
            "insufficient_handling": _binary([row["semantic"].get("insufficient_handling_correct") for row in insufficient]),
            "quality_status": quality,
            "semantic_review_kinds": {kind: sum(row["semantic"].get("review_kind") == kind for row in valid)
                                      for kind in ("human", "independent_ai")},
            "interval_note": "Wilson applies only to binary question outcomes; purposive correlated samples do not establish population guarantees."}


def aggregate(rows, baseline_rows=None):
    """Keep denominators and scope/type groups visible; pair only identical gold."""
    def unique(items):
        result = {(row["id"], row["scope_id"]): row for row in items}
        if len(result) != len(items):
            raise ValueError("Duplicate answer evaluation question/scope identity")
        return result
    current = unique(rows)
    report = _summary(rows)
    for key in ("category", "scope_id"):
        report["by_" + key] = {value: _summary([row for row in rows if row[key] == value])
                               for value in sorted({row[key] for row in rows})}
    if baseline_rows is not None:
        baseline = unique(baseline_rows)
        if baseline.keys() != current.keys():
            raise ValueError("Paired answer evaluation requires the same complete question/scope set")
        comparisons = {}
        for metric in ("top5_recall", "context_recall", "complete_correct"):
            counts = {"improved": 0, "tied": 0, "regressed": 0, "pending": 0}
            for key, row in current.items():
                other = baseline[key]
                if row.get("question_sha256") != other.get("question_sha256"):
                    raise ValueError("Paired answer evaluation gold changed")
                if not row["answerable"]:
                    continue
                if row.get("error") or other.get("error"):
                    counts["pending"] += 1
                    continue
                if metric == "complete_correct":
                    a, b = row["semantic"].get(metric), other["semantic"].get(metric)
                else:
                    layer = "top5" if metric == "top5_recall" else "context"
                    a = row[layer]["original_recall"] if row.get(layer) else None
                    b = other[layer]["original_recall"] if other.get(layer) else None
                counts["pending" if a is None or b is None else "improved" if a > b else "regressed" if a < b else "tied"] += 1
            comparisons[metric] = counts
        report["paired"] = comparisons
    return report
