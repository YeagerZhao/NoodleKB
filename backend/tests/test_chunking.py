"""Source round-trip and meaningful structural boundaries, without a database."""

import pytest

from noodlekb.chunking import CHUNK_PROFILE, chunk_markdown, chunk_pdf
from noodlekb.markdown import markdown_lines, parse_markdown


def resolve_markdown(content, locator):
    lines = markdown_lines(content, keepends=True)
    text = "".join(lines[locator["line_start"] - 1:locator["line_end"]])
    if "char_start" in locator:
        text = text[locator["char_start"]:locator["char_end"]]
    return text


@pytest.mark.parametrize("newline,final", [("\n", True), ("\r\n", True), ("\n", False), ("\r\n", False)])
def test_prelude_and_nested_headings_are_covered_once_and_round_trip(newline, final):
    rows = ["Preface before heading", "", "# Book", "intro", "## Part", "body", "### Detail", "formula", "## End", "last"]
    content = newline.join(rows) + (newline if final else "")
    _, headings, _ = parse_markdown(content, "fallback")
    chunks = chunk_markdown(content, headings, max_chars=100)
    assert "".join(chunk.text for chunk in chunks) == content
    assert [chunk.section_path for chunk in chunks] == [[], ["Book"], ["Book", "Part"], ["Book", "Part", "Detail"], ["Book", "End"]]
    assert all(resolve_markdown(content, chunk.locator) == chunk.text for chunk in chunks)


def test_fence_math_and_table_are_not_split_when_the_block_fits():
    code = "```python\n# not a heading\n\nprint('value')\n```\n\n"
    table = "| key | value |\n| --- | --- |\n| a | b |\n\n"
    math = "$$\nx + y\n\n= z\n$$\n"
    content = code + table + math
    chunks = chunk_markdown(content, max_chars=max(map(len, [code, table, math])))
    assert [chunk.text for chunk in chunks] == [code, table, math]
    assert all(chunk.section_path == [] for chunk in chunks)
    assert all(resolve_markdown(content, chunk.locator) == chunk.text for chunk in chunks)


def test_explicit_old_view_headings_are_not_reparsed():
    content = "# It was not a heading in this stored view\nbody\n"
    chunks = chunk_markdown(content, headings=[])
    assert len(chunks) == 1 and chunks[0].section_path == []
    assert chunks[0].text == content


def test_long_fence_and_single_line_have_reproducible_ranges():
    content = "# Title\r\n```text\r\n" + "知识点" * 40 + "\r\n" + "tail\r\n" * 12 + "```\r\n"
    chunks = chunk_markdown(content, max_chars=25)
    assert all(len(chunk.text) <= 25 for chunk in chunks)
    assert "".join(chunk.text for chunk in chunks) == content
    assert any("char_start" in chunk.locator for chunk in chunks)
    assert all(resolve_markdown(content, chunk.locator) == chunk.text for chunk in chunks)


def test_blank_input_and_blank_lines_have_shared_line_boundaries():
    assert chunk_markdown("\r\n \n") == []
    assert markdown_lines("a\r\n\r\n") == ["a", ""]
    assert markdown_lines("a\r\n\r\n", keepends=True) == ["a\r\n", "\r\n"]
    content = "\n\n# Title\n\nbody\n\n"
    chunks = chunk_markdown(content)
    assert all(resolve_markdown(content, chunk.locator) == chunk.text for chunk in chunks)
    assert sum(chunk.text.count("body") for chunk in chunks) == 1


def test_pdf_blocks_captions_and_long_text_have_fixed_locations():
    artifact = {
        "blocks": [
            {"block_id": "p1-b1", "page": 1, "type": "heading", "text": "Chapter"},
            {"block_id": "p1-b2", "page": 1, "type": "text", "text": "definition" * 4},
            {"block_id": "p2-b3", "page": 2, "type": "image", "text": "Figure caption"},
            {"block_id": "p2-b4", "page": 2, "type": "text", "text": "42"},
        ],
        "headings": [{"block_id": "p1-b1", "page": 1, "title": "Chapter", "level": 1}],
        "visuals": [{"visual_id": "p2-v1", "page": 2, "type": "image", "caption": ""}],
    }
    chunks = chunk_pdf(artifact, max_chars=18)
    assert all(chunk.section_path == ["Chapter"] for chunk in chunks)
    assert not any("visual_id" in chunk.locator for chunk in chunks)
    for block in artifact["blocks"]:
        block_chunks = [chunk for chunk in chunks if chunk.locator["block_id"] == block["block_id"]]
        assert "".join(chunk.text for chunk in block_chunks) == block["text"]
        for chunk in block_chunks:
            locator = chunk.locator
            assert locator["page"] == block["page"]
            assert block["text"][locator.get("char_start", 0):locator.get("char_end", len(block["text"]))] == chunk.text
    assert any(chunk.text == "42" for chunk in chunks)  # Numeric content is not guessed to be a footer.
    assert any(chunk.text == "Figure caption" for chunk in chunks)
    assert chunk_pdf({"blocks": [], "headings": [], "visuals": artifact["visuals"]}) == []


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize("opening,closing", [("```", "```"), ("```python", "```"), ("````text", "`````"), ("~~~python", "~~~~")])
def test_fence_adjacent_to_prose_remains_complete(newline, opening, closing):
    fence = newline.join([opening, "x", closing])
    # The opening delimiter fits after the prose; the full fenced block does not.
    prefix_size = 1800 - len(opening) - 2 * len(newline)
    prose = "p" * prefix_size + newline
    content = prose + fence
    chunks = chunk_markdown(content, headings=[])
    assert [chunk.text for chunk in chunks] == [prose, fence]
    assert all(chunk.text.strip() for chunk in chunks)
    assert "".join(chunk.text for chunk in chunks) == content
    assert all(resolve_markdown(content, chunk.locator) == chunk.text for chunk in chunks)


def test_default_limit_regression_fence_opening_stays_with_its_code():
    prose = "p" * 1794 + "\n"
    fence = "```\nx\n```"
    chunks = chunk_markdown(prose + fence, headings=[])
    assert [chunk.text for chunk in chunks] == [prose, fence]
    assert all(resolve_markdown(prose + fence, chunk.locator) == chunk.text for chunk in chunks)


@pytest.mark.parametrize("text,expected_offsets", [
    ("a" * 8 + " " * 8, [(0, 8)]),
    ("a" * 8 + " " * 8 + "b" * 8, [(0, 8), (16, 24)]),
])
def test_pdf_blank_subchunks_are_skipped_without_shifting_later_offsets(text, expected_offsets):
    artifact = {
        "blocks": [{"block_id": "p1-b1", "page": 1, "type": "text", "text": text}],
        "headings": [{"block_id": "p1-b1", "page": 1, "title": "Chapter", "level": 1}],
    }
    chunks = chunk_pdf(artifact, max_chars=8)
    assert all(chunk.text.strip() for chunk in chunks)
    assert [(chunk.locator["char_start"], chunk.locator["char_end"]) for chunk in chunks] == expected_offsets
    assert all(chunk.section_path == ["Chapter"] for chunk in chunks)
    for chunk in chunks:
        assert chunk.locator["page"] == 1 and chunk.locator["block_id"] == "p1-b1"
        assert text[chunk.locator["char_start"]:chunk.locator["char_end"]] == chunk.text


@pytest.mark.parametrize("limit", [0, -1, True, 1.5])
def test_chunk_limits_are_positive_integers(limit):
    with pytest.raises(ValueError):
        chunk_markdown("text", max_chars=limit)
    with pytest.raises(ValueError):
        chunk_pdf({"blocks": [], "headings": []}, max_chars=limit)
    assert "half-open" in CHUNK_PROFILE
