"""Small hits recover only their touched structural passages, with exact cites."""
from copy import deepcopy

from noodlekb.access import OWNER
from noodlekb.qa_context import build_context
from noodlekb.retrieval import _fragment_matches
from test_neighbor_context import SourceService, text_of


def exact_units(service, context):
    for unit in context["units"]:
        citation = unit["citation"]
        assert citation["revision_id"] == "rev" and citation["view_id"] == "view"
        assert _fragment_matches(service.read_revision(**citation["read_args"]), citation["locator"], unit["text"])


def test_markdown_recovers_truncated_multiline_paragraph_without_neighbors():
    service = SourceService("# A\n\nBeginning condition.\nTarget definition.\nFinal qualification.\n\nUnrelated next paragraph.\n\n## B\nForbidden.\n")
    hit = service.hit("target", 4, 4)
    snapshot = deepcopy(hit)
    result = build_context(service, [hit], OWNER, len, expansion="passage")
    unit, = result["units"]
    assert unit["text"] == "Beginning condition.\nTarget definition.\nFinal qualification.\n\n"
    assert unit["citation"]["locator"] == {"line_start": 3, "line_end": 6}
    assert "Unrelated" not in text_of(result) and "Forbidden" not in text_of(result)
    assert unit["origin_chunk_ids"] == unit["chunk_ids"] == ["target"] and hit == snapshot
    exact_units(service, result)


def test_markdown_recovers_partial_line_and_fenced_code_unit():
    service = SourceService("# A\n\nBefore prose.\n```python\na = 1\nb = 2\n```\nAfter prose.\n")
    hit = service.hit("code", 5, 5)
    hit["locator"] |= {"char_start": 2, "char_end": 4}
    hit["text"] = "= "
    result = build_context(service, [hit], OWNER, len, expansion="passage")
    assert text_of(result) == "```python\na = 1\nb = 2\n```\n"
    exact_units(service, result)


def pdf_service():
    service = SourceService("")
    service.headings = [{"block_id": "h1", "page": 1}, {"block_id": "h2", "page": 1}]
    service.blocks = [{"block_id": key, "page": page, "text": text, "type": kind}
                      for key, page, text, kind in [("h1", 1, "A", "heading"),
                          ("b1", 1, "Condition before TARGET and qualification after.", "text"),
                          ("h2", 1, "B", "heading"), ("b2", 1, "Other section", "text"),
                          ("p2", 2, "Other page", "text")]]
    return service


def test_pdf_recovers_entire_touched_block_without_other_sections_or_pages():
    service = pdf_service()
    text = service.blocks[1]["text"]
    start = text.index("TARGET")
    hit = service.match("pdf", 1, 1, "TARGET") | {"kind": "PDF", "locator":
        {"page": 1, "block_id": "b1", "char_start": start, "char_end": start+6}, "text": "TARGET"}
    result = build_context(service, [hit], OWNER, len, expansion="passage")
    assert text_of(result) == text and "Other" not in text_of(result)
    assert result["units"][0]["citation"]["locator"]["parts"] == [
        {"block_id": "b1", "char_start": 0, "char_end": len(text)}]
    exact_units(service, result)


def test_passage_does_not_bridge_saved_heading_boundaries():
    service = SourceService("## A\nFirst.\n## B\nSecond.\n")
    hit = service.hit("cross", 2, 4)
    result = build_context(service, [hit], OWNER, len, expansion="passage")
    assert text_of(result) == hit["text"]
    assert any(s["reason"] == "cross_heading" for s in result["audit"]["expansion_skipped"])
    exact_units(service, result)


def test_oversized_parent_passage_keeps_original_without_claiming_completion():
    service = SourceService("# A\n\n" + "Q"*2200 + "TARGET\n\n")
    hit = service.hit("small", 3, 3)
    hit["locator"] |= {"char_start": 2200, "char_end": 2206}
    hit["text"] = "TARGET"
    result = build_context(service, [hit], OWNER, len, expansion="passage")
    assert text_of(result) == "TARGET"
    assert result["units"][0]["source_roles"] == ["match"]
    assert any(s["reason"] == "hit_budget" for s in result["audit"]["expansion_skipped"])
    exact_units(service, result)


def test_two_partial_hits_merge_one_completed_passage_and_keep_both_origins():
    service = SourceService("# A\n\nFirst necessary condition.\nSecond necessary condition.\n\n")
    hits = [service.hit("one", 3, 3), service.hit("two", 4, 4)]
    result = build_context(service, hits, OWNER, len, expansion="passage")
    unit, = result["units"]
    assert unit["text"].count("First necessary") == unit["text"].count("Second necessary") == 1
    assert set(unit["origin_chunk_ids"]) == set(unit["chunk_ids"]) == {"one", "two"}
    exact_units(service, result)


def test_total_budget_keeps_original_hit_before_passage_completion():
    service = SourceService("# A\n\n" + "Background. "*25 + "\nTARGET\n" + "Qualification. "*25 + "\n\n")
    hit = service.hit("small", 4, 4)
    baseline = build_context(service, [hit], OWNER, len)
    result = build_context(service, [hit], OWNER, len, baseline["audit"]["reference_tokens"], expansion="passage")
    assert text_of(result) == text_of(baseline) == hit["text"]
    assert result["audit"]["included_chunk_ids"] == ["small"]
    assert any(s["reason"] == "total_budget" for s in result["audit"]["expansion_skipped"])
    exact_units(service, result)
