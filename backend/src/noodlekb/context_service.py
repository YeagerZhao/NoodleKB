"""Trusted single-search context retrieval, independent of answer generation."""
from time import perf_counter

from .access import OWNER
from .errors import KnowledgeError
from .indexing import normalize_prefix
from .qa_context import assemble_units, build_context, reference_count, validate_expansion
from .evidence_selection import select_matches
from .qa_state import verify_current


def context_counter(service):
    tokenizer = getattr(service.index_profile, "tokenizer", None)
    return service.answer_token_counter or (tokenizer.count if tokenizer is not None else reference_count)


def assemble_context(service, search_result, actor, prefix, kind, counter, *, budget=None, expansion="none", counter_identity=None):
    """Only an in-process trusted search result belongs here, never client JSON."""
    verify_current(service, search_result["matches"], actor, prefix, kind, search_result)
    preset = search_result.get("actual_preset")
    threshold = getattr(service, f"{preset}_min_score", None) if preset in {"fast", "enhanced"} else None
    try:
        if threshold is not None:
            # Verify every original hit before filtering: a low score must not
            # hide damaged snapshots, mismatched text or revoked fixed reads.
            assemble_units(service, search_result["matches"], actor)
        kept, selection = select_matches(search_result["matches"], preset=preset, threshold=threshold)
        context = build_context(service, kept, actor, counter, budget, expansion=expansion,
                                counter_identity=counter_identity)
        context["audit"]["selection"] = selection
    except KnowledgeError:
        # A revoked fixed read must not bypass the same current-state diagnosis.
        verify_current(service, search_result["matches"], actor, prefix, kind, search_result)
        raise
    verify_current(service, search_result["matches"], actor, prefix, kind, search_result)
    return context


def retrieve_context(service, query, prefix=None, kind=None, top_k=5, *, actor=OWNER,
                     mode=None, allow_query_cloud=False, allow_rerank_cloud=False, expansion="none", preset=None):
    service._require_running()
    validate_expansion(expansion)
    if any(type(value) is not bool for value in (allow_query_cloud, allow_rerank_cloud)):
        raise KnowledgeError("INVALID_PERMISSION", "外发许可必须为布尔值。", 422)
    if type(top_k) is not int or not 1 <= top_k <= 5:
        raise KnowledgeError("INVALID_RANGE", "上下文 top_k 须为1至5。", 422)
    prefix = normalize_prefix(prefix)
    started = perf_counter()
    found = service.search(query, prefix=prefix, kind=kind, top_k=top_k, actor=actor, mode=mode,
                           allow_cloud=allow_query_cloud, allow_rerank_cloud=allow_rerank_cloud, preset=preset)
    search_seconds = perf_counter()-started
    context = assemble_context(service, found, actor, prefix, kind, context_counter(service), expansion=expansion)
    return {"query": query, "retrieval": found, "context": context,
            "timing": {"search_seconds": search_seconds, "total_seconds": perf_counter()-started}}
