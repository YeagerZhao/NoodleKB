"""No fixed global context cap; actual message limits still gate provider calls."""
import pytest

from noodlekb.access import OWNER
from noodlekb.answers import AnswerConfig
from noodlekb.errors import KnowledgeError
from noodlekb.part_evidence import select_part_evidence
from noodlekb.qa_context import build_context
from noodlekb.semantic_evidence import select_evidence
from test_answer_evaluation import modules, question, result, service_for
from test_neighbor_context import SourceService
from test_part_evidence import Choices, route, unit
from test_rag_search import FakeSelection


def large_context_source():
    text = "".join(f"# Section {i}\n\nFact {i}: " + "x" * 700 + "\n\n" for i in range(12))
    service = SourceService(text)
    return service, [service.hit(f"c{i}", 3 + 4*i, 3 + 4*i) for i in range(12)]


def test_default_keeps_independent_evidence_that_old_global_budget_dropped():
    service, hits = large_context_source()
    capped = build_context(service, hits, OWNER, len, budget=6000)
    context = build_context(service, hits, OWNER, len)
    assert capped["audit"]["dropped_chunk_ids"]
    assert len(context["units"]) == len(hits)
    assert context["audit"]["reference_tokens"] > 6000
    assert context["audit"]["budget_reference_tokens"] is None
    assert not context["audit"]["dropped_chunk_ids"]


def test_explicit_caller_budget_can_exceed_old_global_limit():
    service, hits = large_context_source()
    context = build_context(service, hits, OWNER, len, budget=40000)
    assert len(context["units"]) == len(hits)
    assert context["audit"]["budget_reference_tokens"] == 40000


@pytest.mark.parametrize("budget", [-1, True, 1.5])
def test_invalid_explicit_budgets_are_rejected(budget):
    with pytest.raises(KnowledgeError, check=lambda e: e.code == "INVALID_CONTEXT_BUDGET"):
        build_context(SourceService(""), [], OWNER, len, budget=budget)


@pytest.mark.parametrize("enhanced", [False, True])
def test_actual_message_limit_rejects_before_any_provider_call(enhanced):
    provider = Choices({}) if enhanced else FakeSelection()
    provider.config = AnswerConfig("synthetic", "https://synthetic.invalid/v1", model="fixture",
                                   input_token_limit=1024, max_output_tokens=100)
    source = unit("E1") | {"text": "x" * 2000}
    with pytest.raises(KnowledgeError, check=lambda e: e.code == "EVIDENCE_INPUT_TOO_LONG"):
        if enhanced:
            select_part_evidence(provider, "Q", {"units": [source]}, [route("Q", "E1")], counter=len)
        else:
            select_evidence(provider, "Q", {"units": [source]}, before_send=lambda: True, counter=len)
    assert provider.calls == []


@pytest.mark.parametrize("budget", [None, 8000])
def test_answer_evaluator_reconstructs_uncapped_and_model_derived_budgets(modules, budget):
    from noodlekb.qa_context import reference_count
    metrics, _ = modules
    value = result()
    service, _, _ = service_for(value)
    context = build_context(service, value["retrieval"]["matches"], OWNER, reference_count, budget,
                            counter_identity="utf8-byte-upper-bound-v1")
    value["context"] = context["audit"]
    row = metrics.evaluate_question(service, question(), {"f-a": "a"})
    assert row["readback_ok"] is True


def test_answer_freeze_rejects_old_fixed_cap_policy(modules):
    metrics, runner = modules
    service, _, _ = service_for()
    configuration = metrics.configuration_for(service)
    assert configuration["context"]["max_reference_tokens"] is None
    runner._check_configuration(configuration)
    configuration["context"]["max_reference_tokens"] = 6000
    with pytest.raises(ValueError, match="fixed mode"):
        runner._check_configuration(configuration)
