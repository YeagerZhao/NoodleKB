"""Preserve evidence and accounting while batching embeddings and parallelizing I/O."""
from copy import deepcopy
from threading import Barrier, Event, Lock, current_thread
from types import SimpleNamespace

import pytest

from noodlekb.embeddings import EmbeddingError, EmbeddingResult
from noodlekb.errors import KnowledgeError
from noodlekb.part_retrieval import retrieve_parts
from noodlekb.reranking import RerankError, RerankResult


def hit(key):
    return {"chunk_id": key, "file_id": "f", "revision_id": "r", "view_id": "v",
            "text": "source " + key, "section_path": [], "locator": {"page": 1}}


def parts(count=2):
    return [{"question": "q"+str(i), "zh": "zh"+str(i), "en": "en"+str(i)} for i in range(count)]


class Scope:
    source_metadata = {("f", "r", "v"): {"title": "Source"}}
    def __init__(self, empty=False):
        self.vectors, self.database_threads, self.empty = [], [], empty
    def vector(self, vector, limit):
        self.vectors.append(vector)
        self.database_threads.append(current_thread().name)
        return [] if self.empty else [hit("b"), hit("a")]
    def lexical(self, query, translation, limit):
        self.database_threads.append(current_thread().name)
        return [] if self.empty else [hit("a"), hit("b")]


class Embeddings:
    @property
    def parallel_safe(self):
        transport = getattr(self, "_transport", None)
        return transport is None or getattr(transport, "parallel_safe", False) is True
    def __init__(self): self.calls=[]
    def embed(self, texts, *, purpose, before_send):
        if before_send() is False: raise EmbeddingError("embedding_not_authorized")
        self.calls.append((list(texts),purpose))
        return EmbeddingResult([[float(i+1),1.0] for i in range(len(texts))], {"total_tokens":19}, .01, "fake")


class Ranker:
    @property
    def parallel_safe(self):
        return self._transport is None or getattr(self._transport, "parallel_safe", False) is True
    def __init__(self, transport=None, barrier=None, release=None, fail=None):
        self._transport, self.barrier, self.release, self.fail = transport,barrier,release,fail
        self.calls, self.lock = [],Lock()
    def rank(self, query, docs, *, before_send, token_counter):
        if before_send() is False: raise RerankError("rerank_not_authorized")
        for doc in docs: token_counter(doc)
        with self.lock: self.calls.append((query,list(docs),current_thread().name))
        if self.barrier: self.barrier.wait(timeout=3)
        if self.release:
            if query=="q0": assert self.release.wait(timeout=3)
            else: self.release.set()
        if query==self.fail: raise RerankError("rerank_provider_http_error")
        return RerankResult(list(reversed(range(len(docs)))), [0.5]*len(docs), {"total_tokens":7}, .01,"fake")


def service(embedding_hook=None, rerank_hook=None):
    return SimpleNamespace(embedding_before_send=embedding_hook,rerank_before_send=rerank_hook,
                           index_profile=SimpleNamespace(embedding_input=lambda title,section,text:"\n".join([title,*section,text])))


def test_duplicate_pdf_text_is_removed_before_rerank_within_each_route_only():
    class Slides(Scope):
        def vector(self, vector, limit):
            return [hit("a"), hit("b") | {"text": "source a"},
                    hit("c") | {"text": "source a", "locator": {"page": 2}}, hit("d")]

        def lexical(self, query, translation, limit):
            return []

    ranker = Ranker()
    matches, routes, _ = retrieve_parts(Slides(), parts(), Embeddings(), ranker, service(), len)
    assert len(ranker.calls) == 2
    for _, docs, _ in ranker.calls:
        assert docs == ["Source\nsource a", "Source\nsource a", "Source\nsource d"]
    assert all([h["chunk_id"] for h in r["pool"]] == ["a", "c", "d"] for r in routes)
    assert all(h["query_parts"] == [0, 1] for h in matches)


def test_one_batch_preserves_language_pair_mapping_and_charges_usage_once():
    scope,embedding,ranker=Scope(),Embeddings(),Ranker()
    queries=parts();queries[1]["en"]=queries[1]["zh"]
    original=deepcopy(queries)
    matches,routes,stats=retrieve_parts(scope,queries,embedding,ranker,service(),len)
    assert embedding.calls==[(["zh0","en0","zh1"],"query")]
    assert scope.vectors[1]==[3.0,1.0]  # one-language original vector remains unaltered
    assert scope.vectors[0]!=scope.vectors[1]
    assert stats["embedding_usage"]=={"total_tokens":19} and stats["embedding_batch_size"]==3
    assert all(r["embedding_usage"]=="shared_batch" for r in routes)
    assert [r["part"] for r in routes]==original and queries==original
    assert [m["chunk_id"] for m in matches]==["a","b"]  # score ties still use chunk ID
    assert all(m["query_parts"]==[0,1] for m in matches)
    assert all(name==current_thread().name for name in scope.database_threads)
    assert stats["rerank_work_seconds"]==pytest.approx(sum(r["timing"]["rerank_seconds"] for r in routes))


def test_reranks_really_overlap_but_output_keeps_original_part_order():
    barrier,release=Barrier(2),Event()
    ranker=Ranker(barrier=barrier,release=release)
    matches,routes,stats=retrieve_parts(Scope(),parts(),Embeddings(),ranker,service(),len)
    assert len({name for _,_,name in ranker.calls})==2
    assert stats["execution_mode"]=="batched_parallel_rerank"
    assert [r["part"]["question"] for r in routes]==["q0","q1"]
    assert all(m["query_parts"]==[0,1] for m in matches)


@pytest.mark.parametrize("transport",[object(),SimpleNamespace(parallel_safe=False)])
def test_unmarked_injected_transport_uses_serial_fallback(transport):
    ranker=Ranker(transport=transport)
    _,_,stats=retrieve_parts(Scope(),parts(),Embeddings(),ranker,service(),len)
    assert stats["execution_mode"]=="batched_serial_rerank"
    assert [q for q,_,_ in ranker.calls]==["q0","q1"]
    assert all(name==current_thread().name for _,_,name in ranker.calls)


def test_explicitly_safe_transport_can_parallelize():
    ranker=Ranker(transport=SimpleNamespace(parallel_safe=True),barrier=Barrier(2))
    _,_,stats=retrieve_parts(Scope(),parts(),Embeddings(),ranker,service(),len)
    assert stats["execution_mode"]=="batched_parallel_rerank" and len(ranker.calls)==2


def test_three_parts_fit_in_one_six_text_batch_and_hooks_keep_all_inputs():
    embedded_inputs=[];rerank_inputs=[]
    svc=service(lambda purpose,texts:embedded_inputs.append((purpose,list(texts))),
                lambda query,docs:rerank_inputs.append((query,list(docs))))
    ranker=Ranker(barrier=Barrier(3));embedding=Embeddings()
    _,routes,stats=retrieve_parts(Scope(),parts(3),embedding,ranker,svc,len)
    assert len(embedding.calls)==1 and len(embedding.calls[0][0])==6
    assert embedded_inputs==[("query",embedding.calls[0][0])]
    assert {q for q,_ in rerank_inputs}=={"q0","q1","q2"}
    assert len(routes)==3 and stats["embedding_batch_size"]==6


def test_failure_in_one_rerank_never_returns_successful_subset():
    ranker=Ranker(barrier=Barrier(2),fail="q1")
    with pytest.raises(KnowledgeError,check=lambda e:e.code=="RERANK_PROVIDER_HTTP_ERROR"):
        retrieve_parts(Scope(),parts(),Embeddings(),ranker,service(),len)
    assert len(ranker.calls)==2  # both already-sent requests were joined


def test_refused_embedding_stops_before_retrieval_or_rerank():
    scope,embedding,ranker=Scope(),Embeddings(),Ranker()
    with pytest.raises(KnowledgeError,check=lambda e:e.code=="EMBEDDING_NOT_AUTHORIZED"):
        retrieve_parts(scope,parts(),embedding,ranker,service(embedding_hook=lambda *args:False),len)
    assert not scope.database_threads and not ranker.calls and not embedding.calls


def test_refused_rerank_hook_sends_no_rerank_requests():
    ranker=Ranker()
    with pytest.raises(KnowledgeError,check=lambda e:e.code=="RERANK_NOT_AUTHORIZED"):
        retrieve_parts(Scope(),parts(),Embeddings(),ranker,service(rerank_hook=lambda *args:False),len)
    assert ranker.calls==[]


def test_single_part_and_empty_pools_do_not_start_threads():
    ranker=Ranker()
    _,routes,stats=retrieve_parts(Scope(),parts(1),Embeddings(),ranker,service(),len)
    assert len(ranker.calls)==1 and ranker.calls[0][2]==current_thread().name
    assert stats["execution_mode"]=="batched_serial_rerank"
    ranker=Ranker()
    matches,routes,stats=retrieve_parts(Scope(empty=True),parts(),Embeddings(),ranker,service(),len)
    assert matches==[] and not ranker.calls
    assert stats["rerank_work_seconds"]==0 and all(not r["matches"] for r in routes)


def test_embedding_wait_overlaps_lexical_but_database_stays_on_caller():
    encoding, lexical = Event(), Event()
    owner = current_thread().name
    checks = []
    class WaitingEmbeddings(Embeddings):
        def embed(self, texts, *, purpose, before_send):
            assert current_thread().name != owner
            assert before_send() is not False
            self.calls.append((list(texts), purpose))
            encoding.set()
            assert lexical.wait(timeout=3), "lexical must run while embedding is waiting"
            return EmbeddingResult([[float(i+1),1.0] for i in range(len(texts))], {"total_tokens":19}, .01, "fake")
    class ConcurrentScope(Scope):
        def lexical(self, *args, **kwargs):
            assert encoding.is_set() and current_thread().name == owner
            lexical.set()
            return super().lexical(*args, **kwargs)
    embedding, scope = WaitingEmbeddings(), ConcurrentScope()
    matches, routes, stats = retrieve_parts(scope, parts(), embedding, Ranker(),
        service(embedding_hook=lambda *args: checks.append(args)), len)
    assert stats["embedding_lexical_parallel"] is True
    assert len(embedding.calls) == len(checks) == 1
    assert all(name == owner for name in scope.database_threads)
    assert stats["retrieval_wall_seconds"] >= stats["embedding_lexical_wall_seconds"] >= 0
    assert stats["lexical_seconds"] == pytest.approx(sum(r["timing"]["lexical_seconds"] for r in routes))
    assert [m["chunk_id"] for m in matches] == ["a", "b"]


def test_lexical_failure_joins_embedding_and_preserves_original_error():
    local_failed, worker_finished = Event(), Event()
    checks = []
    class RetryBoundaryEmbeddings(Embeddings):
        def embed(self, texts, *, purpose, before_send):
            try:
                assert before_send() is not False
                self.calls.append((list(texts),purpose))
                assert local_failed.wait(timeout=3)
                raise EmbeddingError("embedding_provider_http_error")
            finally:
                worker_finished.set()
    class BrokenScope(Scope):
        def lexical(self, *args, **kwargs):
            local_failed.set()
            raise KnowledgeError("LEXICAL_UNAVAILABLE", "Synthetic local failure", 503)
    embedding, ranker = RetryBoundaryEmbeddings(), Ranker()
    with pytest.raises(KnowledgeError, check=lambda e:e.code == "LEXICAL_UNAVAILABLE"):
        retrieve_parts(BrokenScope(), parts(), embedding, ranker,
                       service(embedding_hook=lambda *args:checks.append(args)), len)
    assert worker_finished.is_set() and len(checks) == len(embedding.calls) == 1
    assert ranker.calls == []


def test_unknown_embedding_transport_keeps_serial_work():
    embedding = Embeddings()
    embedding._transport = object()
    owner, threads = current_thread().name, []
    _, _, stats = retrieve_parts(Scope(), parts(), embedding, Ranker(),
        service(embedding_hook=lambda *args:threads.append(current_thread().name)), len)
    assert stats["embedding_lexical_parallel"] is False and threads == [owner]


@pytest.mark.parametrize("provider", ["embedding", "rerank", "answer"])
@pytest.mark.parametrize("transport, expected", [
    (None, True), (object(), False),
    (SimpleNamespace(parallel_safe=False), False),
    (SimpleNamespace(parallel_safe=True), True),
])
def test_builtin_clients_declare_readonly_transport_capability(provider, transport, expected):
    from noodlekb.answers import AnswerClient, AnswerConfig
    from noodlekb.embeddings import EmbeddingClient, EmbeddingConfig
    from noodlekb.part_retrieval import _parallel_safe
    from noodlekb.reranking import RerankClient, RerankConfig
    if provider == "embedding":
        client = EmbeddingClient(EmbeddingConfig("synthetic", "https://synthetic.invalid/v1"), transport=transport)
    elif provider == "rerank":
        client = RerankClient(RerankConfig("synthetic", "https://synthetic.invalid/rerank"), transport=transport)
    else:
        client = AnswerClient(AnswerConfig("synthetic", "https://synthetic.invalid/v1", model="fixture"), transport=transport)
    try:
        assert client.parallel_safe is expected
        assert _parallel_safe(client) is expected
        with pytest.raises(AttributeError):
            client.parallel_safe = not expected
    finally:
        client.close()


def test_unmarked_custom_ranker_without_transport_stays_on_caller():
    class UnknownRanker:
        def __init__(self):
            self.delegate, self.active, self.peak_active = Ranker(), 0, 0
        def rank(self, *args, **kwargs):
            self.active += 1
            self.peak_active = max(self.peak_active, self.active)
            try:
                return self.delegate.rank(*args, **kwargs)
            finally:
                self.active -= 1
    ranker = UnknownRanker()
    _, routes, stats = retrieve_parts(Scope(), parts(), Embeddings(), ranker, service(), len)
    assert stats["execution_mode"] == "batched_serial_rerank"
    assert ranker.peak_active == 1 and len(ranker.delegate.calls) == 2
    assert all(name == current_thread().name for _, _, name in ranker.delegate.calls)
    assert [r["part"]["question"] for r in routes] == ["q0", "q1"]


def test_unmarked_custom_embedding_without_transport_stays_on_caller():
    class UnknownEmbedding:
        def __init__(self): self.delegate, self.threads = Embeddings(), []
        def embed(self, *args, **kwargs):
            self.threads.append(current_thread().name)
            return self.delegate.embed(*args, **kwargs)
    embedding = UnknownEmbedding()
    _, _, stats = retrieve_parts(Scope(), parts(), embedding, Ranker(), service(), len)
    assert stats["embedding_lexical_parallel"] is False
    assert embedding.threads == [current_thread().name]
