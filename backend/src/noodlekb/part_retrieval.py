"""Batch query embeddings, then bounded parallel reranking with stable part order."""
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from threading import Event, Lock
from time import perf_counter

from .embeddings import EmbeddingError
from .errors import KnowledgeError
from .provider_http import public_error_message
from .hybrid import rrf_merge
from .reranking import RerankError
from .vector_retrieval import merged_query_vector


def _round_robin(routes):
    results, seen = [], {}
    for rank in range(5):
        for part, route in enumerate(routes):
            if rank >= len(route):
                continue
            hit = route[rank]
            cid = hit["chunk_id"]
            if cid in seen:
                seen[cid]["query_parts"].append(part)
            else:
                value = dict(hit, query_parts=[part])
                seen[cid] = value
                results.append(value)
    return results


def _parallel_safe(client):
    # A default client creates its own transport for every call. Injected test
    # or custom transports must explicitly own their concurrent lifecycle.
    transport = getattr(client, "_transport", None)
    return transport is None or getattr(transport, "parallel_safe", False) is True


def retrieve_parts(scope, parts, embedding, reranker, service, counter):
    """Return matches, routes, stats; only network reranking runs in workers.

    Original L20/V20 admission, RRF parameters, tie order and per-part Top5 are
    unchanged. A failure never returns the other tasks' successful subset.
    """
    stats = {key: 0.0 for key in ("embedding_seconds", "vector_seconds", "lexical_seconds",
                                 "fusion_seconds", "rerank_seconds", "rerank_work_seconds")}
    texts, ranges = [], []
    for part in parts:
        own = list(dict.fromkeys([part["zh"], part["en"]]))
        start = len(texts)
        texts.extend(own)
        ranges.append((start, len(texts)))
    if not texts:
        return [], [], stats | {"embedding_usage": "not_requested", "embedding_batch_size": 0,
                                "execution_mode": "empty"}
    hook = service.embedding_before_send
    started = perf_counter()
    try:
        embedded = embedding.embed(texts, purpose="query", before_send=
            lambda: hook("query", texts) if hook is not None else True)
    except EmbeddingError as error:
        raise KnowledgeError(error.code.upper(), public_error_message(error, "查询向量"), 503) from None
    stats["embedding_seconds"] = perf_counter() - started
    stats.update(embedding_usage=embedded.usage, embedding_batch_size=len(texts))

    # Database connections/transactions and source caches remain on the caller
    # thread. Query vectors are mapped by input index, never by completion time.
    routes, jobs = [], []
    metadata = scope.source_metadata
    for part, (start, end) in zip(parts, ranges):
        timing = {}
        begun = perf_counter()
        vectors = scope.vector(merged_query_vector(embedded.vectors[start:end]), limit=20)
        timing["vector_seconds"] = perf_counter() - begun
        begun = perf_counter()
        lexical = scope.lexical(part["zh"], translation=part["en"], limit=20)
        timing["lexical_seconds"] = perf_counter() - begun
        begun = perf_counter()
        pool = rrf_merge(lexical, vectors, k=10, limit=20, weights=(2.0, 3.0))
        timing["fusion_seconds"] = perf_counter() - begun
        for key, seconds in timing.items():
            stats[key] += seconds
        docs = [service.index_profile.embedding_input(
            metadata[(hit["file_id"], hit["revision_id"], hit["view_id"])]["title"],
            hit["section_path"], hit["text"]) for hit in pool]
        routes.append({"part": part, "lexical": lexical, "vector": vectors, "pool": pool,
                       "matches": [], "embedding_usage": "shared_batch", "timing": timing,
                       "rerank": {"usage": "not_requested", "seconds": 0}})
        if pool:
            jobs.append((len(routes)-1, part["question"], pool, docs))
        else:
            timing["rerank_seconds"] = 0.0

    stopped, hook_lock, counter_lock = Event(), Lock(), Lock()
    first_error = []
    hook = service.rerank_before_send
    def safe_count(text):
        with counter_lock:
            return counter(text)
    def rank_one(job):
        index, query, pool, docs = job
        def permit():
            # Budget/owner callbacks stay serialized. The lock is released
            # before network I/O; cancellation prevents later outbound sends.
            with hook_lock:
                return False if stopped.is_set() else (hook(query, docs) if hook is not None else True)
        begun = perf_counter()
        try:
            ranked = reranker.rank(query, docs, token_counter=safe_count, before_send=permit)
            indices = sorted(ranked.order, key=lambda i: (-ranked.scores[i], pool[i]["chunk_id"]))
            hits = [pool[i] | {"score": ranked.scores[i]} for i in indices[:5]]
            return index, hits, {"usage": ranked.usage, "seconds": ranked.elapsed_seconds}, perf_counter()-begun
        except Exception as error:
            with hook_lock:
                if not first_error:
                    first_error.append(error)
                stopped.set()
            raise

    parallel = len(jobs) > 1 and _parallel_safe(reranker)
    stats["execution_mode"] = "batched_parallel_rerank" if parallel else "batched_serial_rerank"
    begun = perf_counter()
    try:
        if parallel:
            # At most three necessary subquestions enter this service. No DB
            # work or late source reads are submitted to this executor.
            with ThreadPoolExecutor(max_workers=min(3, len(jobs)), thread_name_prefix="noodlekb-rerank") as executor:
                futures = [executor.submit(rank_one, job) for job in jobs]
                completed, pending = wait(futures, return_when=FIRST_EXCEPTION)
                if any(future.exception() is not None for future in completed):
                    stopped.set()
                    for future in pending:
                        future.cancel()
                    # Already-sent requests are bounded by the provider adapter;
                    # executor shutdown joins them before request resources close.
                    raise first_error[0]
                ranked_jobs = [future.result() for future in futures]
        else:
            ranked_jobs = [rank_one(job) for job in jobs]
    except RerankError as error:
        raise KnowledgeError(error.code.upper(), public_error_message(error, "重排"), 503) from None
    stats["rerank_seconds"] = perf_counter() - begun
    for index, hits, info, seconds in ranked_jobs:
        routes[index]["matches"] = hits
        routes[index]["rerank"] = info
        routes[index]["timing"]["rerank_seconds"] = seconds
        stats["rerank_work_seconds"] += seconds
    return _round_robin([route["matches"] for route in routes]), routes, stats
