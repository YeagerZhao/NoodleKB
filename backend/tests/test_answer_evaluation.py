"""Answer metrics and blind-test freeze gates; synthetic, no DB/network."""
from copy import deepcopy
import hashlib
import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from noodlekb.access import Actor, OWNER
from noodlekb.qa import PROMPT_HASH
from noodlekb.qa_context import build_context, reference_count
from noodlekb.retrieval import _read_args


@pytest.fixture
def modules(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    return importlib.import_module("rag_answer_evaluation"), importlib.import_module("evaluate_answers")


def reference(text="alpha", source="a", **extra):
    return {"source_id": source, "quote": text,
            "locator": {"kind": "markdown_lines", "start_line": 1, "end_line": 1}, **extra}


def question(*refs, answerable=True):
    return {"id": "q", "split": "dev", "category": "multi_evidence", "question": "synthetic query",
            "answerable": answerable,
            "necessary_fact_groups": [{"alternatives": [ref]} for ref in (refs or (reference(),))]}


def hit(text="alpha beta"):
    identity = {"file_id": "f-a", "revision_id": "r-a", "view_id": "v-a"}
    locator = {"line_start": 1, "line_end": 1}
    return {**identity, "chunk_id": "chunk-a", "text": text, "locator": locator,
            "read_args": _read_args(**identity, locator=locator)}


def result():
    candidate = hit()
    citation = {key: value for key, value in candidate.items() if key not in {"chunk_id", "text"}}
    citation["citation_id"] = "E1"
    return {"claims": [{"text": "A supported candidate statement", "citation_ids": ["E1"]}],
            "citations": [citation], "evidence_gaps": [], "retrieval": {"matches": [candidate]},
            "context": {"included_chunk_ids": ["chunk-a"], "dropped_chunk_ids": []},
            "generation": {"requested_model": "synthetic-model", "actual_model": "synthetic-model",
                           "profile_hash": "answer-profile", "prompt_hash": PROMPT_HASH},
            "timing": {"total_seconds": .1}}


def audited(text="alpha"):
    value = result()
    value["_evaluation"] = {"readback_ok": True, "context_units": [{"text": text, "citation": value["citations"][0]}]}
    return value


def service_for(value=None, *, expansion="none"):
    value = result() if value is None else value
    document = {**{key: hit()[key] for key in ("file_id", "revision_id", "view_id")}, "text": "alpha beta", "headings": []}
    reads, calls = [], []
    def read(**kwargs):
        reads.append(kwargs)
        return document
    service = SimpleNamespace(index_profile=SimpleNamespace(hash="chunk-profile", tokenizer=None),
                              embedding_client=None, answer_token_counter=None,
                              answer_client=SimpleNamespace(config=SimpleNamespace(
                                  profile_hash="answer-profile", model="synthetic-model", input_token_limit=16000, max_output_tokens=1200)),
                              read_revision=read)
    context = build_context(service, value["retrieval"]["matches"], OWNER, reference_count, 6000,
                            expansion=expansion, counter_identity="utf8-byte-upper-bound-v1")
    value["context"] = context["audit"] | {"counter_identity": "utf8-byte-upper-bound-v1"}
    value["citations"] = [context["units"][0]["citation"]]
    def ask(query, **kwargs):
        calls.append(kwargs)
        return value
    service.ask_knowledge = ask
    return service, reads, calls


def test_unverified_ids_do_not_imply_context_coverage_or_readback(modules):
    metrics, _ = modules
    row = metrics.score_result(question(reference(), reference("beta", projection_status="PARSE_GAP")), result(), {"f-a": "a"})
    assert row["top5"]["original_recall"] == .5
    assert row["context"] is None and row["readback_ok"] is None
    assert row["semantic"]["complete_correct"] is None
    assert row["semantic"]["status"] == "pending"


def test_context_coverage_uses_actual_unit_text_not_included_chunk_ids(modules):
    metrics, _ = modules
    row = metrics.score_result(question(reference(), reference("beta")), audited("alpha"), {"f-a": "a"})
    assert row["top5"]["original_recall"] == 1
    assert row["context"]["original_recall"] == .5
    assert row["readback_ok"] is True


def test_inaccessible_gold_group_is_retained_and_insufficiency_not_self_graded(modules):
    metrics, _ = modules
    from rag_eval_scopes import PreparedScope
    scope = PreparedScope(Actor("reader"), "A", frozenset({("f-a", "r-a", "v-a")}), frozenset({"a"}))
    q = question(reference(), reference("hidden", "b"), answerable=False)
    q.update(scope_id="reader-A", expected_eligible_source_ids=["a"])
    row = metrics.score_result(q, audited(), {"f-a": "a", "f-b": "b"}, scope)
    assert row["necessary_groups"] == 2 and row["inaccessible_groups"] == 1
    assert row["top5"]["scope_recall"] == 1 and row["top5"]["original_recall"] == .5
    assert row["insufficient_applicable"] and row["semantic"]["insufficient_handling_correct"] is None


def test_unknown_or_wrongly_bound_citation_cannot_pass(modules):
    metrics, _ = modules
    value = audited()
    value["citations"][0]["revision_id"] = "wrong-revision"
    with pytest.raises(ValueError, match="identity"):
        metrics.score_result(question(), value, {"f-a": "a"})
    value = audited()
    value["claims"][0]["citation_ids"] = ["unknown"]
    with pytest.raises(ValueError, match="citation IDs"):
        metrics.score_result(question(), value, {"f-a": "a"})


def test_evaluate_question_reconstructs_fixed_context_with_actual_actor(modules):
    metrics, _ = modules
    from rag_eval_scopes import PreparedScope
    service, reads, calls = service_for()
    scope = PreparedScope(Actor("reader"), "A", frozenset({("f-a", "r-a", "v-a")}), frozenset({"a"}))
    q = question()
    q.update(scope_id="reader-A", expected_eligible_source_ids=["a"])
    reads.clear()
    row = metrics.evaluate_question(service, q, {"f-a": "a"}, scope, mode="lexical")
    assert row["context"]["original_recall"] == 1 and row["readback_ok"]
    assert calls[0]["actor"] == scope.actor and calls[0]["prefix"] == "A"
    assert reads and all(call["actor"] == scope.actor for call in reads)
    assert all(call["revision_id"] == "r-a" and call["view_id"] == "v-a" for call in reads)


def test_read_errors_and_model_changes_are_not_successful_refusals(modules):
    metrics, _ = modules
    service, _, _ = service_for()
    service.read_revision = lambda **kwargs: (_ for _ in ()).throw(PermissionError("revoked"))
    with pytest.raises(PermissionError):
        metrics.evaluate_question(service, question(), {"f-a": "a"})
    value = result()
    value["generation"]["actual_model"] = "unexpected-model"
    service, _, _ = service_for(value)
    with pytest.raises(ValueError, match="model"):
        metrics.evaluate_question(service, question(), {"f-a": "a"})


def test_aggregate_preserves_pending_binary_denominators_and_pairs(modules):
    metrics, _ = modules
    row = metrics.score_result(question(reference(), reference("beta")), audited(), {"f-a": "a"})
    baseline = deepcopy(row)
    baseline["context"]["original_recall"] = 0
    report = metrics.aggregate([row], [baseline])
    assert report["complete_correct"] == {"successes": 0, "reviewed": 0, "pending": 1, "rate": None, "wilson95": None}
    assert report["by_scope_id"]["owner_all"]["completed_count"] == 1
    assert report["paired"]["context_recall"]["improved"] == 1
    assert report["paired"]["complete_correct"]["pending"] == 1
    assert metrics.wilson(13, 16) == pytest.approx([.5699111903802586, .9340840092857187])
    assert metrics.wilson(4, 4) == pytest.approx([.5101091635454027, 1])
    assert not metrics.aggregate([])["complete"]
    baseline["question_sha256"] = "changed"
    with pytest.raises(ValueError, match="gold changed"):
        metrics.aggregate([row], [baseline])


def frozen_inputs(tmp_path):
    runtime = {"schema": "g2eval_" + "a" * 32, "sources": [], "knowledge_root": str(tmp_path)}
    runtime_raw = json.dumps(runtime).encode()
    (tmp_path / "runtime.json").write_bytes(runtime_raw)
    dev = {"questions": [question()]}
    dev_raw = json.dumps(dev).encode()
    (tmp_path / "dev.json").write_bytes(dev_raw)
    dataset = {"status": "frozen", "runtime_file": "runtime.json", "runtime_sha256": hashlib.sha256(runtime_raw).hexdigest(),
               "question_files": {"dev": "dev.json", "heldout": "never-open.json"},
               "question_sha256": {"dev": hashlib.sha256(dev_raw).hexdigest(), "heldout": "unopened"}}
    dataset_path = tmp_path / "dataset.json"
    dataset_path.write_text(json.dumps(dataset), encoding="utf-8")
    repository = tmp_path / "repo"
    code = repository / "backend/src/noodlekb/qa.py"
    code.parent.mkdir(parents=True)
    code.write_text("# synthetic frozen implementation", encoding="utf-8")
    return dataset_path, repository, code


def test_dev_loader_never_opens_unselected_heldout_file(modules, tmp_path):
    _, runner = modules
    dataset, _, _ = frozen_inputs(tmp_path)
    loaded = runner.load_inputs(dataset)
    assert [q["id"] for q in loaded["questions"]] == ["q"]
    assert not (tmp_path / "never-open.json").exists()


def test_heldout_requires_freeze_before_any_input_or_factory_read(modules, tmp_path, monkeypatch):
    _, runner = modules
    with pytest.raises(ValueError, match="freeze manifest"):
        runner.load_inputs(tmp_path / "absent-dataset.json", "heldout")
    def unexpected(*args, **kwargs):
        pytest.fail("service factory imported before blind-test freeze gate")
    monkeypatch.setattr(runner.importlib, "import_module", unexpected)
    args = SimpleNamespace(output=str(runner.ROOT / ".local/unused.json"), split="all", freeze_manifest=None)
    with pytest.raises(ValueError, match="freeze-manifest"):
        runner.run(args)


def test_configuration_and_code_tampering_rejected_before_unsealing(modules, tmp_path):
    metrics, runner = modules
    dataset, repository, code = frozen_inputs(tmp_path)
    service, _, _ = service_for()
    config = metrics.configuration_for(service)
    manifest = tmp_path / "freeze.json"
    manifest.write_text(json.dumps(runner.make_freeze_manifest(dataset, config, repository_root=repository)), encoding="utf-8")
    changed = deepcopy(config)
    changed["context"]["input_token_limit"] += 1
    with pytest.raises(ValueError, match="configuration changed"):
        runner.load_inputs(dataset, "heldout", freeze_manifest=manifest, configuration=changed, repository_root=repository)
    code.write_text("# changed implementation", encoding="utf-8")
    with pytest.raises(ValueError, match="configuration changed"):
        runner.load_inputs(dataset, "heldout", freeze_manifest=manifest, configuration=config, repository_root=repository)
    assert not (tmp_path / "never-open.json").exists()


def test_valid_freeze_reads_only_explicit_heldout_split(modules, tmp_path):
    metrics, runner = modules
    dataset_path, repository, _ = frozen_inputs(tmp_path)
    data = json.loads(dataset_path.read_text())
    heldout_raw = json.dumps({"questions": [question() | {"id": "synthetic-heldout"}]}).encode()
    (tmp_path / "heldout.json").write_bytes(heldout_raw)
    data["question_files"]["heldout"] = "heldout.json"
    data["question_sha256"]["heldout"] = hashlib.sha256(heldout_raw).hexdigest()
    dataset_path.write_text(json.dumps(data), encoding="utf-8")
    (tmp_path / "dev.json").unlink()
    service, _, _ = service_for()
    config = metrics.configuration_for(service)
    manifest = tmp_path / "freeze.json"
    manifest.write_text(json.dumps(runner.make_freeze_manifest(dataset_path, config, repository_root=repository)), encoding="utf-8")
    loaded = runner.load_inputs(dataset_path, "heldout", freeze_manifest=manifest, configuration=config, repository_root=repository)
    assert [q["id"] for q in loaded["questions"]] == ["synthetic-heldout"]


def test_experiment_fingerprint_is_a_value_snapshot(modules):
    metrics, _ = modules
    service, _, _ = service_for()
    service.answer_evaluation_configuration = {"route": "vector"}
    before = metrics.configuration_for(service)
    service.answer_evaluation_configuration["route"] = "rerank"
    assert before["experiment"]["route"] == "vector"
    assert metrics.configuration_for(service) != before



def test_selected_gold_changes_are_detected_before_scoring(modules, tmp_path):
    _, runner = modules
    dataset, _, _ = frozen_inputs(tmp_path)
    loaded = runner.load_inputs(dataset)
    (tmp_path / "dev.json").write_text('{"questions": []}', encoding="utf-8")
    with pytest.raises(ValueError, match="fingerprint changed"):
        runner._validate_input_files(loaded)


def test_freeze_requires_model_and_stable_counter_identity(modules, tmp_path):
    metrics, runner = modules
    dataset, repository, _ = frozen_inputs(tmp_path)
    service, _, _ = service_for()
    config = metrics.configuration_for(service)
    config["context"]["counter_identity"] = "injected-reference"
    with pytest.raises(ValueError, match="identified context counter"):
        runner.make_freeze_manifest(dataset, config, repository_root=repository)
    with pytest.raises(ValueError, match="actual model"):
        runner.make_freeze_manifest(dataset, {}, repository_root=repository)



def test_library_rechecks_frozen_code_after_scoring(modules, tmp_path, monkeypatch):
    metrics, runner = modules
    dataset, repository, code = frozen_inputs(tmp_path)
    service, _, _ = service_for()
    config = metrics.configuration_for(service)
    manifest = tmp_path / "freeze.json"
    manifest.write_text(json.dumps(runner.make_freeze_manifest(dataset, config, repository_root=repository)), encoding="utf-8")
    inputs = runner.load_inputs(dataset, freeze_manifest=manifest, configuration=config, repository_root=repository)
    monkeypatch.setattr(runner, "_validate_corpus", lambda *args: None)
    def change_code(*args, **kwargs):
        code.write_text("# changed while evaluating", encoding="utf-8")
        return metrics.score_result(question(), audited(), {"f-a": "a"})
    monkeypatch.setattr(runner, "evaluate_question", change_code)
    with pytest.raises(ValueError, match="configuration changed"):
        runner.evaluate_inputs(service, inputs)


def test_invalid_manifest_is_rejected_before_factory_import(modules, tmp_path, monkeypatch):
    metrics, runner = modules
    dataset, repository, _ = frozen_inputs(tmp_path)
    service, _, _ = service_for()
    config = metrics.configuration_for(service)
    manifest = tmp_path / "freeze.json"
    manifest.write_text(json.dumps(runner.make_freeze_manifest(dataset, config, repository_root=repository)), encoding="utf-8")
    def unexpected(*args, **kwargs):
        pytest.fail("factory imported for an invalid implementation freeze")
    monkeypatch.setattr(runner.importlib, "import_module", unexpected)
    args = SimpleNamespace(output=str(runner.ROOT / ".local/unused.json"), split="heldout", freeze_manifest=manifest, dataset=dataset)
    with pytest.raises(ValueError, match="configuration changed"):
        runner.run(args)



def test_freeze_manifest_itself_is_immutable_during_run(modules, tmp_path):
    metrics, runner = modules
    dataset, repository, _ = frozen_inputs(tmp_path)
    service, _, _ = service_for()
    config = metrics.configuration_for(service)
    manifest = tmp_path / "freeze.json"
    manifest.write_text(json.dumps(runner.make_freeze_manifest(dataset, config, repository_root=repository)), encoding="utf-8")
    loaded = runner.load_inputs(dataset, freeze_manifest=manifest, configuration=config, repository_root=repository)
    manifest.write_text(manifest.read_text() + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="freeze manifest changed"):
        runner._validate_input_files(loaded)



def rerank_service():
    value = result()
    value["retrieval"].update(actual_mode="hybrid", rerank={
        "requested": True, "actual": True, "degraded_reason": None, "profile_hash": "rerank-profile",
        "model": "synthetic-rerank", "pool_count": 30, "usage": "unknown", "elapsed_seconds": .01, "rrf_k": 10})
    service, reads, calls = service_for(value)
    service.allow_rerank_cloud = True
    service.rerank_client = SimpleNamespace(config=SimpleNamespace(profile_hash="rerank-profile", model="synthetic-rerank"))
    return service, value, reads, calls


def test_rerank_configuration_and_call_keep_permissions_independent(modules):
    metrics, _ = modules
    service, _, _, calls = rerank_service()
    config = metrics.configuration_for(service, mode="hybrid", allow_rerank_cloud=True)
    assert config["allow_rerank_cloud"] and config["rerank_policy_allowed"]
    assert not config["allow_query_cloud"] and not config["allow_generation_cloud"]
    assert config["rerank_profile_hash"] == "rerank-profile"
    row = metrics.evaluate_question(service, question(), {"f-a": "a"}, mode="hybrid", allow_rerank_cloud=True)
    assert calls[0]["allow_rerank_cloud"] is True
    assert calls[0]["allow_query_cloud"] is False and calls[0]["allow_generation_cloud"] is False
    assert row["rerank"]["actual"] is True
    assert row["semantic"]["status"] == "pending"


@pytest.mark.parametrize("override", [
    {"actual": False, "degraded_reason": "rerank_timeout"},
    {"actual": False, "degraded_reason": None},
    {"actual": True, "degraded_reason": "rerank_budget"},
    {"requested": False}, {"profile_hash": "other-profile"}, {"model": "other-model"},
    {"pool_count": 41}, {"pool_count": 0}, {"pool_count": True}, {"rrf_k": 60},
])
def test_rerank_degraded_or_mismatched_candidate_is_not_effective(modules, override):
    metrics, _ = modules
    service, value, _, _ = rerank_service()
    value["retrieval"]["rerank"].update(override)
    with pytest.raises(ValueError, match="not a valid rerank evaluation"):
        metrics.evaluate_question(service, question(), {"f-a": "a"}, mode="hybrid", allow_rerank_cloud=True)


def test_rerank_missing_metadata_and_query_fallback_are_not_effective(modules):
    metrics, _ = modules
    service, value, _, _ = rerank_service()
    value["retrieval"].pop("rerank")
    with pytest.raises(ValueError, match="not a valid rerank evaluation"):
        metrics.evaluate_question(service, question(), {"f-a": "a"}, mode="hybrid", allow_rerank_cloud=True)
    service, value, _, _ = rerank_service()
    value["retrieval"]["actual_mode"] = "lexical"
    with pytest.raises(ValueError, match="not a valid rerank evaluation"):
        metrics.evaluate_question(service, question(), {"f-a": "a"}, mode="hybrid", allow_rerank_cloud=True)


def test_rerank_requires_hybrid_and_global_policy_before_asking(modules):
    metrics, _ = modules
    service, _, _, calls = rerank_service()
    with pytest.raises(ValueError, match="requires hybrid"):
        metrics.evaluate_question(service, question(), {"f-a": "a"}, mode="vector", allow_rerank_cloud=True)
    assert calls == []
    service.allow_rerank_cloud = False
    with pytest.raises(ValueError, match="global policy"):
        metrics.evaluate_question(service, question(), {"f-a": "a"}, mode="hybrid", allow_rerank_cloud=True)
    assert calls == []


def test_rerank_permission_and_profile_are_frozen_before_heldout_read(modules, tmp_path):
    metrics, runner = modules
    dataset, repository, _ = frozen_inputs(tmp_path)
    service, _, _, _ = rerank_service()
    config = metrics.configuration_for(service, mode="hybrid", allow_rerank_cloud=True)
    manifest = tmp_path / "freeze.json"
    manifest.write_text(json.dumps(runner.make_freeze_manifest(dataset, config, repository_root=repository)), encoding="utf-8")
    for key, value in (("allow_rerank_cloud", False), ("rerank_profile_hash", "changed"), ("rerank_policy_allowed", False)):
        changed = deepcopy(config)
        changed[key] = value
        with pytest.raises(ValueError, match="configuration changed|global permission"):
            runner.load_inputs(dataset, "heldout", freeze_manifest=manifest, configuration=changed, repository_root=repository)
    incomplete = deepcopy(config)
    incomplete.pop("allow_rerank_cloud")
    with pytest.raises(ValueError, match="actual model"):
        runner.make_freeze_manifest(dataset, incomplete, repository_root=repository)
    assert not (tmp_path / "never-open.json").exists()


def test_rerank_cli_flag_is_independent_and_defaults_off(modules, monkeypatch):
    import sys
    _, runner = modules
    captured = []
    monkeypatch.setattr(runner, "run", lambda args: captured.append(args))
    base = ["evaluate_answers.py", "--dataset", "synthetic-dataset", "--output", "synthetic-output", "--service-factory", "synthetic:factory"]
    monkeypatch.setattr(sys, "argv", base)
    runner.main()
    assert captured[-1].allow_rerank_cloud is False
    monkeypatch.setattr(sys, "argv", base + ["--mode", "hybrid", "--allow-rerank-cloud"])
    runner.main()
    assert captured[-1].allow_rerank_cloud is True
    assert not captured[-1].allow_query_cloud and not captured[-1].allow_generation_cloud



def test_rerank_cannot_silently_change_a_nonconsenting_baseline(modules):
    metrics, _ = modules
    service, _, _, _ = rerank_service()
    with pytest.raises(ValueError, match="independent permission"):
        metrics.evaluate_question(service, question(), {"f-a": "a"}, mode="hybrid")



def test_expansion_policy_is_explicit_and_changes_configuration_profile(modules):
    metrics, runner = modules
    from noodlekb.qa_context import CONTEXT_SCHEMA_VERSION, context_profile_hash
    service, _, _ = service_for()
    default = metrics.configuration_for(service)
    adjacent = metrics.configuration_for(service, expansion="adjacent")
    assert default["context"]["expansion"] == "none"
    assert default["context"]["context_schema_version"] == CONTEXT_SCHEMA_VERSION
    assert adjacent["context"]["max_hit_reference_tokens"] == 1800
    assert adjacent["context"]["context_profile_hash"] == context_profile_hash("adjacent", "utf8-byte-upper-bound-v1")
    assert default["context"]["context_profile_hash"] != adjacent["context"]["context_profile_hash"]
    runner._check_configuration(default)
    runner._check_configuration(adjacent)
    with pytest.raises(ValueError, match="none or adjacent"):
        metrics.configuration_for(service, expansion="automatic")


@pytest.mark.parametrize("key,value", [
    ("context_schema_version", "old-schema"), ("context_profile_hash", "wrong-profile"),
    ("max_hit_reference_tokens", 1801), ("expansion", "none"),
])
def test_freeze_binds_expansion_schema_profile_and_limit_before_read(modules, tmp_path, key, value):
    metrics, runner = modules
    dataset, repository, _ = frozen_inputs(tmp_path)
    service, _, _ = service_for()
    config = metrics.configuration_for(service, expansion="adjacent")
    manifest = tmp_path / "freeze.json"
    manifest.write_text(json.dumps(runner.make_freeze_manifest(dataset, config, repository_root=repository)), encoding="utf-8")
    changed = deepcopy(config)
    changed["context"][key] = value
    with pytest.raises(ValueError, match="context schema|expansion|profile"):
        runner.load_inputs(dataset, "heldout", freeze_manifest=manifest, configuration=changed, repository_root=repository)
    assert not (tmp_path / "never-open.json").exists()


def test_current_none_and_adjacent_freezes_cannot_be_interchanged(modules, tmp_path):
    metrics, runner = modules
    dataset, repository, _ = frozen_inputs(tmp_path)
    service, _, _ = service_for()
    plain = metrics.configuration_for(service)
    adjacent = metrics.configuration_for(service, expansion="adjacent")
    manifest = tmp_path / "freeze.json"
    manifest.write_text(json.dumps(runner.make_freeze_manifest(dataset, plain, repository_root=repository)), encoding="utf-8")
    before = manifest.read_bytes()
    with pytest.raises(ValueError, match="configuration changed"):
        runner.load_inputs(dataset, "heldout", freeze_manifest=manifest, configuration=adjacent, repository_root=repository)
    assert manifest.read_bytes() == before
    assert not (tmp_path / "never-open.json").exists()


def test_historical_freeze_is_preserved_and_rejected_for_current_context(modules, tmp_path):
    metrics, runner = modules
    dataset, repository, _ = frozen_inputs(tmp_path)
    service, _, _ = service_for()
    config = metrics.configuration_for(service)
    historical = runner.make_freeze_manifest(dataset, config, repository_root=repository)
    assert historical["schema"] == "noodlekb-answer-freeze-v2"
    historical["schema"] = "noodlekb-answer-freeze-v1"
    manifest = tmp_path / "historical-freeze.json"
    manifest.write_text(json.dumps(historical), encoding="utf-8")
    before = manifest.read_bytes()
    with pytest.raises(ValueError, match="Historical answer freeze schema"):
        runner.load_inputs(dataset, "heldout", freeze_manifest=manifest, configuration=config, repository_root=repository)
    assert manifest.read_bytes() == before
    assert not (tmp_path / "never-open.json").exists()


def test_old_or_different_context_protocol_is_not_silently_treated_as_none(modules):
    metrics, _ = modules
    value = result()
    service, _, _ = service_for(value)
    value["context"].pop("context_schema_version")
    with pytest.raises(ValueError, match="old or mismatched frozen context"):
        metrics.evaluate_question(service, question(), {"f-a": "a"})
    service, _, _ = service_for()
    with pytest.raises(ValueError, match="old or mismatched frozen context"):
        metrics.evaluate_question(service, question(), {"f-a": "a"}, expansion="adjacent")


def test_adjacent_evaluation_uses_actual_expanded_units_and_same_actor(modules):
    metrics, _ = modules
    from rag_eval_scopes import PreparedScope
    service, _, calls = service_for()
    scope = PreparedScope(Actor("reader"), "A", frozenset({("f-a", "r-a", "v-a")}), frozenset({"a"}))
    full = "# Heading\n\nalpha\n\nbeta\n"
    identity = {key: hit()[key] for key in ("file_id", "revision_id", "view_id")}
    reads = []
    def read(**kwargs):
        assert kwargs["actor"] == scope.actor
        reads.append(kwargs)
        text = full
        if "line_start" in kwargs:
            text = "".join(full.splitlines(keepends=True)[kwargs["line_start"]-1:kwargs["line_end"]])
        return identity | {"text": text, "headings": [{"line_start": 1}]}
    service.read_revision = read
    candidate = hit("alpha\n")
    candidate["locator"] = {"line_start": 3, "line_end": 3}
    candidate["read_args"] = _read_args(**identity, locator=candidate["locator"])
    context = build_context(service, [candidate], scope.actor, reference_count, 6000,
                            expansion="adjacent", counter_identity="utf8-byte-upper-bound-v1")
    value = result()
    value["retrieval"]["matches"] = [candidate]
    value["context"] = context["audit"]
    value["citations"] = [unit["citation"] for unit in context["units"]]
    value["claims"] = [{"text": "alpha and beta", "citation_ids": [item["citation_id"] for item in value["citations"]]}]
    def ask(query, **kwargs):
        calls.append(kwargs)
        assert kwargs["expansion"] == "adjacent"
        return value
    service.ask_knowledge = ask
    alpha = reference() | {"locator": {"kind": "markdown_lines", "start_line": 3, "end_line": 3}}
    beta = reference("beta") | {"locator": {"kind": "markdown_lines", "start_line": 5, "end_line": 5}}
    q = question(alpha, beta) | {"scope_id": "reader-A", "expected_eligible_source_ids": ["a"]}
    scored = metrics.evaluate_question(service, q, {"f-a": "a"}, scope, mode="lexical", expansion="adjacent")
    assert scored["top5"]["original_recall"] == .5
    assert scored["context"]["original_recall"] == 1
    assert scored["readback_ok"] is True and reads
    assert calls[-1]["actor"] == scope.actor and calls[-1]["prefix"] == "A"
    assert scored["result"]["context"]["origin_chunk_ids"] == [candidate["chunk_id"]]
    assert scored["semantic"]["status"] == "pending"


def test_expansion_cli_defaults_none_and_forwards_adjacent(modules, monkeypatch):
    import sys
    _, runner = modules
    captured = []
    monkeypatch.setattr(runner, "run", lambda args: captured.append(args))
    base = ["evaluate_answers.py", "--dataset", "synthetic-dataset", "--output", "synthetic-output", "--service-factory", "synthetic:factory"]
    monkeypatch.setattr(sys, "argv", base)
    runner.main()
    assert captured[-1].expansion == "none"
    monkeypatch.setattr(sys, "argv", base + ["--expansion", "adjacent"])
    runner.main()
    assert captured[-1].expansion == "adjacent"


def test_library_forwards_expansion_and_records_current_output_schema(modules, tmp_path, monkeypatch):
    metrics, runner = modules
    dataset, _, _ = frozen_inputs(tmp_path)
    inputs = runner.load_inputs(dataset)
    service, _, _ = service_for()
    observed = []
    monkeypatch.setattr(runner, "_validate_corpus", lambda *args: None)
    def evaluate(service_arg, q, aliases, scope, **kwargs):
        observed.append(kwargs)
        return metrics.score_result(q, audited(), {"f-a": "a"})
    monkeypatch.setattr(runner, "evaluate_question", evaluate)
    report = runner.evaluate_inputs(service, inputs, expansion="adjacent")
    assert observed[0]["expansion"] == "adjacent"
    assert report["schema"] == "noodlekb-answer-evaluation-v2"
    assert report["configuration"]["context"]["expansion"] == "adjacent"
