from types import SimpleNamespace

import pytest

from noodlekb.access import OWNER
from noodlekb.answers import AnswerConfig, AnswerResult
from noodlekb.errors import KnowledgeError
from noodlekb.qa import ask_knowledge
from noodlekb.qa_context import build_context


class FakeAnswers:
    config = AnswerConfig("synthetic-key", "https://answer.example/v1", model="fake")
    def __init__(self, payload=None, change=None):
        self.calls = []
        self.change = change
        self.payload = payload or {"claims": [{"text": "The fixture requires both conditions.", "citation_ids": ["E1"]}],
                                   "citations": ["E1"], "evidence_gaps": []}
    def generate(self, messages, *, before_send):
        assert before_send() is not False
        self.calls.append(messages)
        if self.change:
            self.change()
        return AnswerResult(self.payload, {"total_tokens": 50}, 0.01, "fake")


class FixtureService:
    def __init__(self):
        self.answer_client = FakeAnswers()
        self.allow_generation_cloud = True
        self.answer_before_send = None
        self.answer_token_counter = len
        self.index_profile = SimpleNamespace(hash="index-v1")
        self.matches = [self.match("a", 1, 2, "condition one\ncondition two\n")]
        self.search_calls = []
        self.read_calls = []
        self.current = True
    def _require_running(self):
        pass
    @staticmethod
    def match(chunk_id, start, end, text):
        args = {"file_id": "file", "revision_id": "rev", "view_id": "view", "line_start": start, "line_end": end}
        return {**args, "chunk_id": chunk_id, "locator": {"line_start": start, "line_end": end}, "text": text,
                "title": "Public fixture", "kind": "MARKDOWN", "section_path": [], "read_args": args}
    def search(self, query, **kwargs):
        self.search_calls.append((query, kwargs))
        return {"matches": self.matches, "actual_mode": "lexical", "index_profile_hash": "index-v1"}
    def read_revision(self, **kwargs):
        self.read_calls.append(kwargs)
        text = "condition one\ncondition two\ncondition three\n"
        if "page" in kwargs:
            return {"file_id": "file", "revision_id": "rev", "view_id": "view", "blocks": [{"block_id": "b", "text": "abcdefghij"}]}
        lines = text.splitlines(keepends=True)
        return {"file_id": "file", "revision_id": "rev", "view_id": "view", "text": "".join(lines[kwargs["line_start"]-1:kwargs["line_end"]])}


@pytest.fixture
def service(monkeypatch):
    service = FixtureService()
    monkeypatch.setattr("noodlekb.qa_state._candidate_is_current", lambda obj, *args: obj.current)
    return service


def test_once_search_fixed_read_once_generation_and_server_owned_citations(service):
    result = ask_knowledge(service, "conditions?", allow_generation_cloud=True)
    assert len(service.search_calls) == len(service.answer_client.calls) == 1
    assert all(read["revision_id"] == "rev" and read["view_id"] == "view" for read in service.read_calls)
    assert result["citations"][0]["read_args"]["line_start"] == 1
    assert result["usage"]["generation"] == {"total_tokens": 50}
    assert result["context"]["counter_is_provider_exact"] is False
    assert result["claims"][0]["citation_ids"] == ["E1"]


@pytest.mark.parametrize("local,requested", [(False, True), (True, False)])
def test_generation_permission_refusal_is_zero_search_and_zero_generation(service, local, requested):
    service.allow_generation_cloud = local
    with pytest.raises(KnowledgeError, check=lambda error: error.code == "ANSWER_NOT_AUTHORIZED"):
        ask_knowledge(service, "private", allow_generation_cloud=requested)
    assert service.search_calls == [] and service.answer_client.calls == []


def test_query_egress_has_separate_opt_in(service):
    ask_knowledge(service, "query", allow_generation_cloud=True, allow_query_cloud=False)
    assert service.search_calls[0][1]["allow_cloud"] is False


def test_empty_evidence_never_generates(service):
    service.matches = []
    result = ask_knowledge(service, "missing", allow_generation_cloud=True)
    assert result["claims"] == [] and result["citations"] == [] and result["evidence_gaps"]
    assert service.answer_client.calls == [] and result["usage"]["generation"] == "not_requested"


@pytest.mark.parametrize("payload", [
    {"claims": [{"text": "made up", "citation_ids": ["E9"]}], "citations": ["E9"], "evidence_gaps": []},
    {"claims": [{"text": "uncited", "citation_ids": []}], "citations": [], "evidence_gaps": []},
    {"claims": [], "citations": [{"citation_id": "E1", "file_id": "wrong"}], "evidence_gaps": []},
    {"claims": [], "citations": [], "evidence_gaps": [], "answer": "unverified"},
])
def test_forged_citations_and_unverified_body_are_rejected(service, payload):
    service.answer_client.payload = payload
    with pytest.raises(KnowledgeError, check=lambda error: error.code == "ANSWER_INVALID_CITATIONS"):
        ask_knowledge(service, "question", allow_generation_cloud=True)


def test_revocation_during_generation_rejects_entire_answer(service):
    service.answer_client.change = lambda: setattr(service, "current", False)
    with pytest.raises(KnowledgeError, check=lambda error: error.code == "ANSWER_EVIDENCE_CHANGED"):
        ask_knowledge(service, "question", allow_generation_cloud=True)
    assert len(service.answer_client.calls) == 1


def test_outbound_hook_rechecks_revocation_before_provider_call(service):
    def revoke(*args):
        service.current = False
    service.answer_before_send = revoke
    with pytest.raises(KnowledgeError, check=lambda error: error.code == "ANSWER_EVIDENCE_CHANGED"):
        ask_knowledge(service, "question", allow_generation_cloud=True)
    assert service.answer_client.calls == []


def test_markdown_real_overlap_merges_and_disjoint_text_stays(service):
    service.matches.append(service.match("b", 2, 3, "condition two\ncondition three\n"))
    context = build_context(service, service.matches, OWNER, len, 6000)
    assert len(context["units"]) == 1
    assert context["units"][0]["text"] == "condition one\ncondition two\ncondition three\n"
    assert context["units"][0]["citation"]["locator"] == {"line_start": 1, "line_end": 3}
    assert context["audit"]["merged_units"] == 1


def test_pdf_overlapping_parts_merge_only_real_char_intervals(service):
    first = service.matches[0] | {"kind": "PDF", "text": "abcdef", "locator": {"page": 2, "block_id": "b", "char_start": 0, "char_end": 6}}
    second = first | {"chunk_id": "b", "text": "efghij", "locator": {"page": 2, "parts": [{"block_id": "b", "char_start": 4, "char_end": 10}], "joiner": "\n\n"}}
    context = build_context(service, [first, second], OWNER, len, 6000)
    unit, = context["units"]
    assert unit["text"] == "abcdefghij"
    assert unit["citation"]["locator"]["parts"] == [{"block_id": "b", "char_start": 0, "char_end": 10}]


def test_budget_drops_whole_low_rank_units_and_reports_chunk_ids(service):
    service.matches.append(service.match("b", 3, 3, "condition three\n"))
    all_context = build_context(service, service.matches, OWNER, len, 6000)
    first_size = len(all_context["units"][0]["rendered"])
    context = build_context(service, service.matches, OWNER, len, first_size)
    assert len(context["units"]) == 1
    assert context["audit"]["dropped_chunk_ids"] == ["b"]
    assert context["audit"]["reference_tokens"] <= first_size


def test_rerank_permission_is_independent_and_passed_to_the_one_search(service):
    result = ask_knowledge(service, "query", allow_generation_cloud=True, allow_query_cloud=False,
                           allow_rerank_cloud=True)
    assert len(service.search_calls) == 1
    assert service.search_calls[0][1]["allow_cloud"] is False
    assert service.search_calls[0][1]["allow_rerank_cloud"] is True
    assert result["retrieval"]["actual_mode"] == "lexical"


def test_rerank_permission_defaults_to_false_and_rejects_non_boolean(service):
    ask_knowledge(service, "query", allow_generation_cloud=True)
    assert service.search_calls[0][1]["allow_rerank_cloud"] is False
    service.search_calls.clear()
    with pytest.raises(KnowledgeError, check=lambda error: error.code == "INVALID_PERMISSION"):
        ask_knowledge(service, "query", allow_generation_cloud=True, allow_rerank_cloud="true")
    assert service.search_calls == []
