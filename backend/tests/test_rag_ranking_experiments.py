"""Algorithm, egress, cache and cumulative-budget invariants; no database/network."""
import importlib
import json
from pathlib import Path
import sys

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from rag_experiment_state import Budget, VectorCache, atomic_json, digest, read_json
from rag_experiment_providers import ExperimentEmbedding, ExperimentRerank, RerankConfig
from noodlekb.embeddings import EmbeddingConfig, EmbeddingError
import rag_ranking_experiments as ranking


def ledger(tmp_path):
    budget = Budget(tmp_path / "budget.json")
    budget.initialize()
    return budget


def config(endpoint="https://example.test/api", model="text-embedding-v4"):
    return EmbeddingConfig("synthetic-key", endpoint, model=model, input_version="title-section-body-v1", chunk_profile="fixture")


def test_failed_and_interrupted_requests_count_and_ledger_cannot_reset(tmp_path):
    budget = ledger(tmp_path)
    identity = budget.reserve("embedding", document_inputs=10, estimated_yuan=0.2, fingerprint="synthetic")
    Budget(budget.path).finish(identity, seconds=2.5, error="embedding_timeout")
    budget.reserve("embedding", document_inputs=2, estimated_yuan=0.1, fingerprint="interrupted")
    totals = Budget(budget.path).summary()["embedding"]
    assert totals == {"attempts": 2, "document_inputs": 12, "estimated_yuan": pytest.approx(.3), "seconds": 32.5}
    with pytest.raises(ValueError, match="already_exists"):
        budget.initialize()
    with pytest.raises(ValueError, match="exhausted"):
        budget.preflight("embedding", attempts=349)
    with pytest.raises(ValueError, match="exhausted"):
        budget.preflight("embedding", estimated_yuan=4.8)
    with pytest.raises(ValueError, match="exhausted"):
        budget.preflight("embedding", document_inputs=1589)
    with pytest.raises(ValueError, match="exhausted"):
        budget.preflight("embedding", seconds=1168)


def test_cache_exact_profile_input_integrity_and_live_revocation(tmp_path):
    cache = VectorCache(tmp_path / "cache.json")
    fp = {"profile": {"dimensions": 2, "model": "v4", "endpoint_hash": "one", "input_role": "document", "template": "t"},
          "input_sha256": "input-one", "binding": {"revision_id": "r1", "view_id": "v1"}}
    calls = []
    authorize = lambda: calls.append(True)
    cache.put(fp, [1, 2], authorize=authorize, provenance={"synthetic": True})
    assert cache.get(fp, authorize=authorize) == [1, 2] and len(calls) == 2
    for change in ({"input_role": "query"}, {"endpoint_hash": "two"}, {"template": "new"}, {"model": "another"}):
        assert cache.get(fp | {"profile": fp["profile"] | change}, authorize=authorize) is None
    assert cache.get(fp | {"input_sha256": "changed"}, authorize=authorize) is None
    assert cache.get(fp | {"binding": {"revision_id": "r2", "view_id": "v1"}}, authorize=authorize) is None
    def revoked():
        raise PermissionError("synthetic revocation")
    with pytest.raises(PermissionError):
        cache.get(fp, authorize=revoked)
    state = read_json(cache.path)
    state["entries"][digest(fp)]["vector"] = [2, 1]
    atomic_json(cache.path, state)
    with pytest.raises(ValueError, match="fingerprint_changed"):
        cache.get(fp, authorize=authorize)


def test_native_roles_distinct_and_denied_egress_zero_calls(tmp_path):
    budget = ledger(tmp_path)
    requests = []
    def handle(request):
        data = json.loads(request.content)
        requests.append((str(request.url), data))
        return httpx.Response(200, json={"output": {"embeddings": [
            {"text_index": i, "embedding": [1.0]+[0.0]*1023} for i,_ in enumerate(data["input"]["texts"])]},
            "usage": {"total_tokens": 3}})
    provider = ExperimentEmbedding(config(), protocol="dashscope-native", budget=budget, price=.5, transport=httpx.MockTransport(handle))
    def revoked():
        raise PermissionError
    with pytest.raises(EmbeddingError, match="not_authorized"):
        provider.embed(["synthetic"], purpose="query", authorize=revoked)
    assert not requests and budget.summary()["embedding"]["attempts"] == 0
    for role in ("document", "query"):
        provider.embed(["synthetic"], purpose=role, authorize=lambda: None)
    assert [r[1]["parameters"]["text_type"] for r in requests] == ["document", "query"]
    assert all(r[0] == "https://example.test/api" for r in requests)
    assert provider.profile("document") != provider.profile("query")
    compatible = ExperimentEmbedding(config(), protocol="compatible", budget=budget, price=.5)
    assert provider.profile("query") != compatible.profile("query")
    assert budget.summary()["embedding"]["document_inputs"] == 1


def test_provider_rate_limit_retries_once_and_exhausted_budget_blocks_send(tmp_path):
    budget = ledger(tmp_path)
    calls = []
    def fail(request):
        calls.append(True)
        return httpx.Response(429, json={"private": "never surfaced"})
    provider = ExperimentEmbedding(config(), protocol="compatible", budget=budget, price=.5, transport=httpx.MockTransport(fail))
    with pytest.raises(EmbeddingError, match="http_error"):
        provider.embed(["synthetic"], purpose="document", authorize=lambda: None)
    assert len(calls) == 2
    assert budget.summary()["embedding"]["attempts"] == 2
    state = read_json(budget.path)
    state["events"][0]["estimated_yuan"] = 5
    atomic_json(budget.path, state)
    with pytest.raises(EmbeddingError, match="not_authorized"):
        provider.embed(["synthetic"], purpose="document", authorize=lambda: None)
    assert len(calls) == 2
    assert budget.summary()["embedding"]["attempts"] == 2


def test_true_cosine_and_finite_rrf_weight_experiment():
    assert ranking.true_cosine([100, 0], [1, 1]) == pytest.approx(2**-.5)
    assert ranking.true_cosine([1e308, 1e308], [1e308, 1e308]) == pytest.approx(1)
    lexical = [{"chunk_id": f"both-{i}", "score": 1} for i in range(1,21)]
    vector = [{"chunk_id": "unique-1", "score": .9}, {"chunk_id": "unique-2", "score": .8}] + [
        {"chunk_id": f"both-{i}", "score": .5} for i in range(1,19)]
    baseline = ranking.merge(lexical, vector)
    weighted = ranking.merge(lexical, vector, (1,4,60))
    assert next(h for h in weighted if h["chunk_id"] == "unique-2")["rrf_score"] == pytest.approx(4/62)
    assert next(h for h in baseline if h["chunk_id"] == "unique-2")["route_ranks"]["lexical"] is None
    assert set(ranking.VARIANTS.values()) == {(1,1,60),(1,4,60),(1,1,10)}
    assert len(weighted) <= 40


def test_rerank_entire_40_pool_token_counter_and_failed_response(tmp_path):
    budget = ledger(tmp_path)
    requests = []
    def handle(request):
        data = json.loads(request.content)
        requests.append(data)
        return httpx.Response(200, json={"output": {"results": [
            {"index": i, "relevance_score": i/40} for i in range(40)]}})
    provider = ExperimentRerank(RerankConfig("https://example.test/rerank", "synthetic"), budget=budget, price=.5,
        transport=httpx.MockTransport(handle), token_counter=lambda text: 900, token_counter_identity="synthetic-reference")
    pool = [{"chunk_id": str(i), "input": "中文"*1400} for i in range(40)]
    result = provider.rerank("question", pool, authorize=lambda: None)
    assert len(requests[0]["input"]["documents"]) == 40 and requests[0]["parameters"]["top_n"] == 40
    assert {h["chunk_id"] for h in result["ranking"]} == {h["chunk_id"] for h in pool}
    assert result["ranking"][0]["chunk_id"] == "39"
    assert result["profile"]["guard_counter"] == "synthetic-reference"
    assert budget.summary()["rerank"]["pairs"] == 40
    provider.transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"output": {"results": [
        {"index": 0, "relevance_score": .9}]*40}}))
    with pytest.raises(ValueError, match="invalid_response"):
        provider.rerank("question", pool, authorize=lambda: None)
    assert budget.summary()["rerank"]["attempts"] == 2


def test_rerank_reserves_final_20_requests_and_one_model(tmp_path):
    budget = ledger(tmp_path)
    for _ in range(60):
        event=budget.reserve("rerank", pairs=1, fingerprint="synthetic", profile_id="one")
        budget.finish(event, seconds=0)
    with pytest.raises(ValueError, match="exhausted"):
        budget.reserve("rerank", pairs=1, fingerprint="synthetic", profile_id="one", reserve_attempts=20)
    with pytest.raises(ValueError, match="profile_count"):
        budget.reserve("rerank", pairs=1, fingerprint="synthetic", profile_id="different")


def test_dev_manifest_rejects_heldout_before_opening_questions(tmp_path):
    atomic_json(tmp_path / "runtime.json", {"schema": "g2eval_"+"a"*32})
    raw = (tmp_path / "runtime.json").read_bytes()
    import hashlib
    atomic_json(tmp_path / "dataset.json", {"status": "frozen", "runtime_file": "runtime.json",
        "runtime_sha256": hashlib.sha256(raw).hexdigest(), "question_files": {"dev": "missing", "heldout": "sealed-never-read"}})
    with pytest.raises(ValueError, match="development_only"):
        ranking.load_development(tmp_path / "dataset.json")


def test_original_and_parse_gap_denominators_and_at_most_five_upper_bound():
    question = {"necessary_fact_groups": [{"alternatives": [{"source_id": "a", "quote": "one",
        "locator": {"kind": "markdown", "start_line": 1, "end_line": 1}}]}, {"alternatives": [
        {"source_id": "a", "quote": "lost", "projection_status": "PARSE_GAP",
         "locator": {"kind": "markdown", "start_line": 2, "end_line": 2}}]}]}
    hit = {"file_id": "f", "chunk_id": "c", "text": "one", "locator": {"line_start": 1, "line_end": 1}}
    result = ranking.evidence(question, [hit, hit], {"f": "a"}, {"a"})
    assert result["original_coverage"] == .5 and result["parsed_coverage"] == 1
    assert result["complete"] is False
    maximum = ranking.carrier_upper_bound(question, [hit, hit], {"f": "a"}, {"a"})
    assert maximum["maximum_covered_groups"] == 1 and maximum["complete_original_facts_possible"] is False


def test_partial_rerank_cannot_pass_development_selection():
    def row(identity, reranked):
        baseline = {"group_ranks": [1, None], "original_coverage": .5, "hit": 1, "mrr": 1, "complete": False}
        candidate = baseline | {"group_ranks": [1, 2], "original_coverage": 1, "complete": True}
        return {"id": identity, "answerable": True, "necessary_fact_groups": [{},{}],
                "metrics_at_5": {"vector": baseline} | ({"rerank": candidate} if reranked else {}),
                "versus_vector": {}}
    summary = ranking.summarize([row("one", True), row("two", False)])
    assert summary["rerank"]["development_rule_eligible"] is False


def test_postgres_numpy_components_normalized_without_relaxing_json_vectors():
    import numpy as np
    from rag_experiment_state import valid_vector
    stored = np.asarray([1.0]+[0.0]*1023, dtype=np.float32)
    assert type(stored[0]) is np.float32
    imported = ranking.postgres_vector(stored, 1024)
    assert imported == [1.0]+[0.0]*1023 and all(type(value) is float for value in imported)
    for invalid in ([True]+[0.0]*1023, [float("nan")]+[0.0]*1023, ["1"]+[0.0]*1023):
        with pytest.raises(ValueError, match="invalid_vector"):
            ranking.postgres_vector(invalid, 1024)
        with pytest.raises(ValueError, match="invalid_vector"):
            valid_vector(invalid, 1024)
    with pytest.raises(ValueError, match="invalid_vector"):
        valid_vector(list(stored), 1024)  # JSON/API/cache validator remains strict.


def test_import_real_postgres_published_vector_components(database, roots):
    """Real PG publication -> numpy float32 -> exact fingerprint import, zero cloud."""
    import hashlib
    from types import SimpleNamespace
    from sqlalchemy import select
    from sqlalchemy.orm import Session
    from noodlekb.models import ChunkEmbedding
    from noodlekb.service import FileService
    from noodlekb.embeddings import EmbeddingClient
    knowledge, data = roots
    public = knowledge / "public.md"
    public.write_text("# Public fixture\n\nA synthetic published vector.\n", encoding="utf-8")
    service = FileService(database, knowledge, data)
    configuration = EmbeddingConfig("synthetic", "https://synthetic.invalid/v1",
        chunk_profile=service.index_profile.hash, input_version="title-section-body-v1")
    calls = []
    def respond(request):
        calls.append(True)
        payload = json.loads(request.content)
        return httpx.Response(200, json={"data": [{"index": i, "embedding": [1.0]+[0.0]*1023}
            for i in range(len(payload["input"]))]})
    service.embedding_client = EmbeddingClient(configuration, transport=httpx.MockTransport(respond))
    service.start()
    try:
        saved = service.sync_markdown("public.md")
        assert service.index_documents()["indexed_count"] == 1
        assert service.index_embeddings(allow_cloud=True)["indexed_count"] == 1
        with Session(database) as session:
            stored = session.scalar(select(ChunkEmbedding))
            assert type(stored.embedding[0]).__module__ == "numpy"
        runtime = {"schema": "synthetic-test-schema", "sources": [{**saved,
            "source_sha256": hashlib.sha256(public.read_bytes()).hexdigest()}]}
        result = ranking.import_published(service, runtime, SimpleNamespace(protocol="compatible", config=configuration))
        assert len(result) == 1
        vector = next(iter(result.values()))["vector"]
        assert vector == [1.0]+[0.0]*1023 and all(type(value) is float for value in vector)
        assert len(calls) == 1  # Only the in-memory publication adapter was called.
    finally:
        service.stop()


def test_approved_attempt_limit_is_local_and_preserves_default_ledgers(tmp_path):
    original = ledger(tmp_path)
    event = original.reserve("rerank", pairs=20, fingerprint="existing")
    original.finish(event, seconds=0)
    state = read_json(original.path)
    historical_events = state["events"]
    state["limits"]["rerank"]["attempts"] = 98
    atomic_json(original.path, state)
    approved = Budget(original.path, rerank_attempt_limit=98)
    assert read_json(approved.path)["events"] == historical_events
    approved.preflight("rerank", attempts=97)
    with pytest.raises(ValueError, match="exhausted"):
        approved.preflight("rerank", attempts=98)
    with pytest.raises(ValueError, match="invalid"):
        Budget(original.path).summary()
    other = Budget(tmp_path / "other-budget.json")
    other.initialize()
    assert read_json(other.path)["limits"]["rerank"]["attempts"] == 80
    assert Budget(other.path).summary()["rerank"]["attempts"] == 0
