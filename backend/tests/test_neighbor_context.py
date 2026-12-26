from copy import deepcopy

import pytest

from noodlekb.access import OWNER
from noodlekb.errors import KnowledgeError
from noodlekb.markdown import markdown_lines, parse_markdown
from noodlekb.qa_context import build_context
from test_qa import FixtureService


class SourceService(FixtureService):
    def __init__(self, text):
        super().__init__()
        self.text = text
        self.headings = parse_markdown(text, "Fixture")[1]
        self.blocks = []
    def hit(self, chunk_id, start, end):
        return self.match(chunk_id, start, end, "".join(markdown_lines(self.text, True)[start-1:end]))
    def read_revision(self, **args):
        self.read_calls.append(args)
        if "page" in args:
            return {"file_id": "file", "revision_id": "rev", "view_id": "view", "headings": self.headings,
                    "blocks": [b for b in self.blocks if b["page"] == args["page"]]}
        lines = markdown_lines(self.text, True)
        return {"file_id": "file", "revision_id": "rev", "view_id": "view", "headings": self.headings,
                "text": "".join(lines[args.get("line_start", 1)-1:args.get("line_end", len(lines))])}


def text_of(context):
    return "".join(u["text"] for u in context["units"])


def test_adjacent_adds_only_one_complete_unit_each_side_without_mutating_hits():
    service = SourceService("# A\n\nBefore paragraph.\n\nTARGET.\n\nAfter paragraph.\n\n## B\n\nOther section.\n")
    hits = [service.hit("target", 5, 6)]
    snapshot = deepcopy(hits)
    baseline = build_context(service, hits, OWNER, len)
    expanded = build_context(service, hits, OWNER, len, expansion="adjacent")
    assert text_of(baseline) == "TARGET.\n\n"
    assert "Before paragraph." in text_of(expanded) and "After paragraph." in text_of(expanded)
    assert "Other section" not in text_of(expanded) and "## B" not in text_of(expanded)
    assert hits == snapshot
    assert all(u["origin_chunk_ids"] == ["target"] for u in expanded["units"])
    assert expanded["audit"]["context_profile_hash"] != baseline["audit"]["context_profile_hash"]
    assert expanded["audit"]["expansion"] == "adjacent"


def test_repeated_title_occurrences_do_not_join_and_blank_units_do_not_count():
    service = SourceService("## Same\n\nBefore.\n\n\nTarget.\n\n## Same\n\nForbidden.\n")
    context = build_context(service, [service.hit("target", 6, 7)], OWNER, len, expansion="adjacent")
    assert "Before." in text_of(context) and "Forbidden." not in text_of(context)
    assert all(u["text"].strip() for u in context["units"])


def test_pdf_uses_same_page_heading_occurrence_and_whole_neighbor_blocks():
    service = SourceService("")
    service.headings = [{"block_id": "h1", "page": 1, "title": "Same", "level": 1},
                        {"block_id": "h2", "page": 1, "title": "Same", "level": 1}]
    service.blocks = [{"block_id": k, "page": page, "type": kind, "text": text} for k,page,kind,text in [
        ("h1",1,"heading","Same"),("b2",1,"text","Before full block"),("b3",1,"text","0123456789"),
        ("b4",1,"text","After full block"),("h2",1,"heading","Same"),("b6",1,"text","Forbidden section"),
        ("b7",2,"text","Forbidden page")]]
    hit = service.match("pdf", 1, 1, "234") | {"kind": "PDF", "locator": {"page": 1, "block_id": "b3", "char_start": 2, "char_end": 5}, "text": "234"}
    context = build_context(service, [hit], OWNER, len, expansion="adjacent")
    text = text_of(context)
    assert "Before full block" in text and "After full block" in text and "234" in text
    assert "0123456789" not in text and "Forbidden" not in text
    assert all(u["citation"]["locator"]["page"] == 1 for u in context["units"])
    parts = [p for u in context["units"] for p in u["citation"]["locator"]["parts"]]
    assert {p["block_id"] for p in parts} == {"b2", "b3", "b4"}

    title = dict(hit, locator={"page": 1, "block_id": "h1"}, text="Same")
    basic = build_context(service, [title], OWNER, len, expansion="passage")
    assert text_of(basic) == "Same"
    assert text_of(build_context(service, [title], OWNER, len, expansion="passage", include_page=True)) == "Same"
    other = dict(title, locator={"page": 3, "block_id": "h3"}, chunk_id="slide3")
    service.blocks.append({"block_id": "h3", "page": 3, "type": "text", "text": "Same"})
    grouped = build_context(service, [title, other], OWNER, len, expansion="passage", include_page=True)
    assert "After full block" in text_of(grouped) and "Forbidden" not in text_of(grouped)
    assert [p["block_id"] for p in grouped["units"][0]["citation"]["locator"]["parts"]] == ["h1","b2","b3","b4"]
    service.blocks[2]["text"] = "long" * 1000
    bounded = build_context(service, [title, other], OWNER, len, expansion="passage", include_page=True)
    assert "Before full block" in text_of(bounded)
    assert "long" not in text_of(bounded) and "After full block" not in text_of(bounded)


def test_original_over_single_hit_limit_stays_exact_and_skips_expansion():
    service = SourceService("Before.\n\n" + "X"*1900 + "\n\nAfter.\n")
    hit = service.hit("large", 3, 4)
    context = build_context(service, [hit], OWNER, len, expansion="adjacent")
    assert text_of(context) == hit["text"]
    assert any(s["reason"] == "original_over_hit_budget" for s in context["audit"]["expansion_skipped"])


def test_total_budget_preserves_both_originals_and_drops_whole_neighbors_first():
    service = SourceService("Before.\n\nTarget.\n\nAfter.\n\n## B\n\nIndependent.\n")
    hits = [service.hit("one", 3, 4), service.hit("two", 9, 9)]
    baseline = build_context(service, hits, OWNER, len)
    limit = baseline["audit"]["reference_tokens"]
    expanded = build_context(service, hits, OWNER, len, limit, expansion="adjacent")
    assert expanded["audit"]["included_chunk_ids"] == ["one", "two"]
    assert text_of(expanded) == text_of(baseline)
    assert expanded["audit"]["reference_tokens"] <= limit
    assert any(s["reason"] == "total_budget" for s in expanded["audit"]["expansion_skipped"])


def test_real_overlap_between_neighbor_and_another_hit_is_not_duplicated():
    service = SourceService("Before.\n\nTarget.\n\nAfter.\n")
    hits = [service.hit("one", 3, 4), service.hit("two", 1, 2)]
    context = build_context(service, hits, OWNER, len, expansion="adjacent")
    assert text_of(context).count("Before.") == 1 and text_of(context).count("Target.") == 1
    assert set(context["audit"]["included_chunk_ids"]) == {"one", "two"}
    assert all(set(u["origin_chunk_ids"]) <= {"one", "two"} for u in context["units"])


def test_oversized_neighbor_is_skipped_whole_not_truncated():
    service = SourceService("B"*2000 + "\n\nTarget.\n\nAfter.\n")
    context = build_context(service, [service.hit("one", 3, 4)], OWNER, len, expansion="adjacent")
    assert "B" not in text_of(context) and "After." in text_of(context)
    assert any(s["reason"] == "hit_budget" for s in context["audit"]["expansion_skipped"])


def test_retrieve_context_does_not_need_generation_and_searches_once(monkeypatch):
    from noodlekb.context_service import retrieve_context
    service = SourceService("Before.\n\nTarget.\n\nAfter.\n")
    service.matches = [service.hit("one", 3, 4)]
    service.answer_client = None
    service.allow_generation_cloud = False
    monkeypatch.setattr("noodlekb.qa_state._candidate_is_current", lambda *args: True)
    result = retrieve_context(service, "Target", expansion="adjacent")
    assert len(service.search_calls) == 1 and result["retrieval"]["matches"] == service.matches
    assert "Before." in text_of(result["context"]) and "After." in text_of(result["context"])


def test_invalid_expansion_is_rejected_before_search(monkeypatch):
    from noodlekb.context_service import retrieve_context
    service = SourceService("Target.\n")
    with pytest.raises(KnowledgeError, check=lambda error: error.code == "INVALID_EXPANSION"):
        retrieve_context(service, "Target", expansion="unbounded")
    assert service.search_calls == []


def test_contiguous_markdown_neighbors_form_one_exact_extended_span():
    from noodlekb.retrieval import _fragment_matches
    service = SourceService("Before.\n\n\nTarget.\n\nAfter.\n")
    context = build_context(service, [service.hit("one", 4, 5)], OWNER, len, expansion="adjacent")
    unit, = context["units"]
    assert unit["citation"]["locator"] == {"line_start": 1, "line_end": 6}
    doc = service.read_revision(**unit["citation"]["read_args"])
    assert _fragment_matches(doc, unit["citation"]["locator"], unit["text"])
    assert set(unit["source_roles"]) == {"match", "before", "after"}


def test_pdf_full_block_neighbors_merge_but_partial_anchor_keeps_actual_gap():
    service = SourceService("")
    service.headings = []
    service.blocks = [{"block_id": f"b{i}", "page": 1, "type": "text", "text": text}
                      for i,text in enumerate(("Before", "Target", "After"))]
    hit = service.match("pdf", 1, 1, "Target") | {"kind": "PDF", "locator": {"page": 1, "block_id": "b1"}, "text": "Target"}
    complete = build_context(service, [hit], OWNER, len, expansion="adjacent")
    unit, = complete["units"]
    assert unit["text"] == "Before\n\nTarget\n\nAfter"
    partial = build_context(service, [hit | {"text": "arg", "locator": {"page": 1, "block_id": "b1", "char_start": 1, "char_end": 4}}], OWNER, len, expansion="adjacent")
    assert len(partial["units"]) == 3 and "Target" not in text_of(partial)


def test_internal_three_stage_evidence_is_not_part_of_public_context_payload():
    from noodlekb.qa_context import assemble_context_before_budget, context_profile_hash, counter_identity_for
    service = SourceService("Before.\n\nTarget.\n\nAfter.\n")
    hits = [service.hit("one", 3, 4)]
    stages = assemble_context_before_budget(service, hits, OWNER, len, expansion="adjacent")
    assert "Before." not in "".join(u["text"] for u in stages["original_units"])
    assert "Before." in "".join(u["text"] for u in stages["expanded_units"])
    trace = {}
    context = build_context(service, hits, OWNER, len, expansion="adjacent", trace=lambda name, units: trace.update({name: units}))
    assert set(trace) == {"original_before_budget", "expanded_before_budget", "after_budget"}
    assert set(context) == {"units", "audit"}
    assert context["audit"]["context_profile_hash"] == context_profile_hash("adjacent", counter_identity_for(len))


def test_saved_heading_positions_are_used_without_reparsing_source():
    service = SourceService("Before.\n\nTarget.\n\nAfter.\n")
    service.headings = [{"line_start": 5, "line_end": 5, "title": "Stored boundary", "level": 1}]
    context = build_context(service, [service.hit("one", 3, 4)], OWNER, len, expansion="adjacent")
    assert "Before." in text_of(context) and "After." not in text_of(context)


def test_saved_heading_end_limits_neighbors_even_without_a_following_title():
    service = SourceService("# Stored\n\nTarget.\n\nForbidden tail.\n")
    service.headings = [{"line_start": 1, "line_end": 4, "title": "Stored", "level": 1}]
    result = build_context(service, [service.hit("one", 3, 4)], OWNER, len, expansion="adjacent")
    assert text_of(result) == "Target.\n\n"


def test_ask_uses_same_adjacent_assembly_with_one_search_and_one_generation(monkeypatch):
    from noodlekb.qa import ask_knowledge
    service = SourceService("Before.\n\nTarget.\n\nAfter.\n")
    service.matches = [service.hit("one", 3, 4)]
    monkeypatch.setattr("noodlekb.qa_state._candidate_is_current", lambda *args: True)
    result = ask_knowledge(service, "Target", expansion="adjacent", allow_generation_cloud=True)
    assert len(service.search_calls) == len(service.answer_client.calls) == 1
    assert result["context"]["expansion"] == "adjacent"
    prompt = service.answer_client.calls[0][-1]["content"]
    assert "Before." in prompt and "After." in prompt
