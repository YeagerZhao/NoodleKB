"""Metrics and frozen-corpus evaluation boundaries, without live providers."""
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from noodlekb.access import OWNER


def runner(name="evaluate_hybrid"):
    path = Path(__file__).resolve().parents[2] / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"{name}_test_runner", path)
    module = importlib.util.module_from_spec(spec)
    with patch.object(sys, "path", [str(path.parent), *sys.path]):
        spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("override", [{"query_prefix": "only-answer"}, {"scope_id": "only-answer"},
                                       {"actor": "owner"}, {"prefix": "only-answer"},
                                       {"expected_scope": {"search_source_ids": ["a", "b"], "prefix": "only-answer"}}])
def test_question_cannot_hide_a_narrow_prefix_behind_full_scope(override):
    module = runner()
    calls = []
    service = SimpleNamespace(search=lambda *a, **kw: calls.append(kw) or {"matches": [], "actual_mode": "lexical"})
    question = {"id": "q", "split": "dev", "category": "no-answer", "answerable": False,
                "question": "synthetic query", "necessary_fact_groups": [],
                "expected_scope": {"query_filter": None, "search_source_ids": ["a", "b"]}} | override
    with pytest.raises(ValueError, match="scope|prefix"):
        module.score_question(service, question, {"f-a": "a", "f-b": "b"}, "lexical", False)
    assert calls == []


def test_v1_cannot_declare_an_empty_corpus_as_its_range():
    with pytest.raises(ValueError, match="scope"):
        runner().validate_question_scope({"expected_scope": {"search_source_ids": []}}, ["a", "b"])


def test_v1_historical_scope_metadata_keeps_owner_search_over_full_corpus():
    module = runner()
    original = {"f-a": "synthetic distractor", "f-b": "synthetic answer"}
    locator = {"line_start": 1, "line_end": 1}

    def search(query, *, prefix, top_k, mode, allow_cloud, actor=OWNER):
        assert actor.is_owner and prefix is None
        return {"actual_mode": mode, "matches": [
            {"file_id": file_id, "locator": locator, "text": text, "read_args": {"file_id": file_id}}
            for file_id, text in original.items()
        ]}

    def read_revision(*, file_id, actor=OWNER):
        assert actor.is_owner
        return {"text": original[file_id]}

    service = SimpleNamespace(search=search, read_revision=read_revision)
    question = {"id": "historical-v1", "split": "dev", "category": "single-answer", "answerable": True,
                "question": "synthetic query", "necessary_fact_groups": [{"alternatives": [
                    {"source_id": "b", "quote": "synthetic answer", "locator": {"kind": "markdown", "start_line": 1, "end_line": 1}}
                ]}], "expected_scope": {"search_source_ids": ["a", "b"], "query_filter": None,
                                          "answer_source_ids": ["b"], "full_corpus_stays_indexed": True,
                                          "scope_note": "The answer is in b; both sources stay in the corpus."}}
    row = module.score_question(service, question, {"f-a": "a", "f-b": "b"}, "lexical", False)
    assert [hit["file_id"] for hit in row["hits"]] == ["f-a", "f-b"]
    assert row["group_ranks"] == [2] and row["readback_ok"]


@pytest.mark.parametrize("change", ["withdrawn", "unindexed"])
def test_frozen_corpus_does_not_drop_a_distractor(database, roots, change):
    from datetime import datetime, timezone
    import hashlib
    from noodlekb.models import SourceFile
    from noodlekb.service import FileService
    module = runner()
    knowledge, data = roots
    service = FileService(database, knowledge, data)
    service.start()
    try:
        sources = []
        for name in ("answer.md", "distractor.md"):
            path = knowledge / name
            path.write_text("# Synthetic\nmargin evidence " + name, encoding="utf-8")
            saved = service.sync_markdown(name)
            sources.append({key: saved[key] for key in ("file_id", "revision_id", "view_id")} |
                           {"source_sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
        service.index_documents()
        runtime = {"sources": sources}
        module.validate_frozen_sources(service, runtime, lexical=True)
        with service.job_transaction() as session:
            row = session.get(SourceFile, sources[1]["file_id"])
            if change == "withdrawn":
                row.withdrawn_at = datetime.now(timezone.utc)
            else:
                row.indexed_view_id = None
        with pytest.raises(ValueError, match="Frozen"):
            module.validate_frozen_sources(service, runtime, lexical=True)
    finally:
        service.stop()


def test_summary_keeps_multi_evidence_and_no_answer_denominators_separate():
    module = runner()
    common = {"elapsed_ms": 10.0, "returned_count": 5}
    rows = [common | {"id": "a", "answerable": True, "recall_at_5": 0.5, "hit_at_5": 1,
                      "mrr_at_5": 1.0, "all_groups_found": False},
            common | {"id": "n", "answerable": False, "recall_at_5": None, "hit_at_5": None,
                      "mrr_at_5": None, "all_groups_found": None}]
    report = module.summarize(rows)
    assert report["answerable_count"] == 1 and report["recall_at_5"] == 0.5
    assert report["mrr_at_5"] == 1 and report["all_evidence_rate"] == 0
    assert report["no_answer_candidates"] == [{"id": "n", "returned_count": 5}]


def test_failed_live_call_still_records_wait_and_unknown_usage(tmp_path, monkeypatch):
    import json
    import httpx
    from noodlekb.embeddings import EmbeddingConfig, EmbeddingError
    module = runner()
    path = tmp_path / "budget.json"
    path.write_text(json.dumps({"request_count": 1, "elapsed_seconds": 0, "prompt_tokens": 29}), encoding="utf-8")
    def timeout(request):
        raise httpx.ReadTimeout("not a public provider message", request=request)
    monkeypatch.setattr("noodlekb.provider_http.sleep", lambda _: None)
    client = module.BudgetedEmbeddingClient(EmbeddingConfig("synthetic-key", "https://example.test/v1"), path,
                                           transport=httpx.MockTransport(timeout))
    try:
        with pytest.raises(EmbeddingError, match="embedding_timeout"):
            client.embed(["public synthetic input"], before_send=lambda: True)
    finally:
        client.close()
    state = json.loads(path.read_text(encoding="utf-8"))
    assert state["elapsed_seconds"] >= 0 and state["usage_complete"] is False
    assert state["request_count"] == 1 and state["prompt_tokens"] == 29


def test_usage_accounting_keeps_only_numeric_token_counts(tmp_path, monkeypatch):
    import json
    from noodlekb.embeddings import EmbeddingResult
    module = runner()
    path = tmp_path / "budget.json"
    path.write_text(json.dumps({"elapsed_seconds": 0, "prompt_tokens": 0, "request_count": 1}), encoding="utf-8")
    config = module.EmbeddingConfig("key", "https://example.invalid/v1")
    monkeypatch.setattr(module.EmbeddingClient, "embed", lambda *a, **kw: EmbeddingResult(
        [[1.0]], {"prompt_tokens": 7, "total_tokens": 7, "detail": {"text": "private response text"}}, 0.1, "test"))
    module.BudgetedEmbeddingClient(config, path).embed(["synthetic input"], before_send=lambda: True)
    stored = path.read_text(encoding="utf-8")
    assert "private response text" not in stored and "synthetic input" not in stored
    state = json.loads(stored)
    assert state["prompt_tokens"] == 7 and state["events"][0]["usage"] == {"prompt_tokens": 7, "total_tokens": 7}


def test_failed_lexical_build_keeps_error_artifact(tmp_path, monkeypatch):
    import hashlib
    import json
    module = runner()
    runtime = {"schema": "g2eval_" + "a" * 32, "knowledge_root": str(tmp_path), "data_root": str(tmp_path / "data"), "sources": []}
    raw = json.dumps(runtime).encode()
    (tmp_path / "runtime.json").write_bytes(raw)
    questions = b'{"questions": []}'
    (tmp_path / "dev.json").write_bytes(questions)
    dataset = {"status": "frozen", "runtime_file": "runtime.json", "runtime_sha256": hashlib.sha256(raw).hexdigest(),
               "question_files": {"dev": "dev.json"}, "question_sha256": {"dev": hashlib.sha256(questions).hexdigest()}}
    path = tmp_path / "dataset.json";path.write_text(json.dumps(dataset), encoding="utf-8")
    fake = SimpleNamespace(start=lambda: None, stop=lambda: None, close=lambda: None,
                           index_documents=lambda: {"errors": [{"code": "SYNTHETIC_FAILURE"}], "skipped_count": 0})
    monkeypatch.setattr(module, "checked_test_database", lambda _: SimpleNamespace(url="unused", connect_args=lambda _: {}))
    monkeypatch.setattr(module, "create_engine", lambda *a, **kw: SimpleNamespace(dispose=lambda: None))
    monkeypatch.setattr(module, "FileService", lambda *a, **kw: fake)
    monkeypatch.setattr(module, "validate_frozen_sources", lambda *a, **kw: None)
    output = tmp_path / "result.json"
    args = SimpleNamespace(dataset=path, split="dev", tokenizer=None, chunk_mode="v2", mode="lexical", budget=None, output=output, allow_cloud=False)
    with pytest.raises(ValueError, match="lexical indexing"):
        module.run(args)
    artifact = json.loads(output.with_suffix(".build.json").read_text(encoding="utf-8"))
    assert artifact["index_build"]["errors"] == [{"code": "SYNTHETIC_FAILURE"}]
