"""Overlap batch embedding I/O with lexical work; keep DB and stable ordering on caller."""
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from threading import Event, Lock
from time import perf_counter

from .embeddings import EmbeddingError
from .errors import KnowledgeError
from .provider_http import public_error_message
from .hybrid import rrf_merge
from .reranking import RerankError
from .retrieval import _distinct_page_hits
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
    # A custom client must declare its own capability, not resemble a provider.
    return getattr(client, "parallel_safe", False) is True


def guarded_hook(hook, guard):
    """Combine a turn's live check with existing provider policy without mutating shared clients."""
    if guard is None:
        return hook

    def check(*args):
        guard()
        return hook(*args) if hook is not None else True
    return check


def retrieve_parts(scope, parts, embedding, reranker, service, counter, *, guard=None):
    """Return matches, routes, stats; only provider network calls run in workers.

    Original L20/V20 admission, RRF parameters, tie order and per-part Top5 are
    unchanged. A failure never returns the other tasks' successful subset.
    """
    retrieval_started = perf_counter()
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
    stopped = Event()
    permission_checked, permitted = Event(), Event()
    hook, hook_lock = guarded_hook(service.embedding_before_send, guard), Lock()
    def permit_embedding():
        try:
            with hook_lock:
                allowed = False if stopped.is_set() else (hook("query", texts) if hook is not None else True)
                if allowed is not False:
                    permitted.set()
                return allowed
        finally:
            permission_checked.set()
    def encode():
        started = perf_counter()
        try:
            return embedding.embed(texts, purpose="query", before_send=permit_embedding), perf_counter()-started
        finally:
            permission_checked.set()  # Validation may fail before the callback.
    def read_lexical():
        results, seconds = [], []
        for part in parts:
            begun = perf_counter()
            results.append(scope.lexical(part["zh"], translation=part["en"], limit=20))
            seconds.append(perf_counter()-begun)
        return results, seconds
    phase_started = perf_counter()
    overlap = _parallel_safe(embedding)
    try:
        if overlap:
            with ThreadPoolExecutor(max_workers=1, thread_name_prefix="noodlekb-embedding") as executor:
                future = executor.submit(encode)
                permission_checked.wait()
                try:
                    if not permitted.is_set() or future.done():
                        future.result()  # Early refusal; never charge the hook twice.
                    lexical_results, lexical_times = read_lexical()
                    embedded, embedding_seconds = future.result()
                except BaseException:
                    stopped.set()
                    future.cancel()
                    raise  # Join before the caller may release its scope.
        else:
            embedded, embedding_seconds = encode()
            lexical_results, lexical_times = read_lexical()
    except EmbeddingError as error:
        raise KnowledgeError(error.code.upper(), public_error_message(error, "查询向量"), 503) from None
    stats.update(embedding_seconds=embedding_seconds, lexical_seconds=sum(lexical_times),
                 embedding_lexical_wall_seconds=perf_counter()-phase_started,
                 embedding_lexical_parallel=overlap,
                 embedding_usage=embedded.usage, embedding_batch_size=len(texts))

    # Database connections/transactions and source caches remain on the caller
    # thread. Query vectors are mapped by input index, never by completion time.
    routes, jobs = [], []
    metadata = scope.source_metadata
    for part, (start, end), lexical, lexical_seconds in zip(parts, ranges, lexical_results, lexical_times):
        timing = {}
        begun = perf_counter()
        vectors = scope.vector(merged_query_vector(embedded.vectors[start:end]), limit=20)
        timing["vector_seconds"] = perf_counter() - begun
        timing["lexical_seconds"] = lexical_seconds
        begun = perf_counter()
        pool = rrf_merge(lexical, vectors, k=10, limit=20, weights=(2.0, 3.0))
        # No refill or cross-question suppression. Re-rank exactly the surviving documents.
        pool = _distinct_page_hits(pool, 20)
        timing["fusion_seconds"] = perf_counter() - begun
        for key in ("vector_seconds", "fusion_seconds"):
            stats[key] += timing[key]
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

    hook_lock, counter_lock = Lock(), Lock()
    first_error = []
    hook = guarded_hook(service.rerank_before_send, guard)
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
    matches = _round_robin([route["matches"] for route in routes])
    stats["retrieval_wall_seconds"] = perf_counter()-retrieval_started
    return matches, routes, stats
