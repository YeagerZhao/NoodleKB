"""Offline source-offset tests; these counters do not model provider tokens."""

import re

import pytest

from noodlekb.chunk_candidates import chunk_markdown_candidate, chunk_pdf_candidate
from noodlekb.chunking import CHUNK_PROFILE, chunk_markdown, chunk_pdf
from noodlekb.markdown import markdown_lines


class CodePointTokenizer:
    """Exactly one test token per Unicode code point, including whitespace."""

    def count(self, text):
        return len(text)

    def spans(self, text):
        return [(index, index + 1) for index in range(len(text))]


class WordTokenizer:
    """Variable-width test tokens, deliberately unlike character estimates."""

    def count(self, text):
        return len(self.spans(text))

    def spans(self, text):
        return [match.span() for match in re.finditer(r"[a-zA-Z]+|.", text, re.DOTALL)]


TOKENS = CodePointTokenizer()


def markdown_range(content, locator):
    lines = markdown_lines(content, keepends=True)
    start = sum(map(len, lines[:locator["line_start"] - 1]))
    stop = sum(map(len, lines[:locator["line_end"]]))
    return (start + locator.get("char_start", 0),
            start + locator["char_end"] if "char_end" in locator else stop)


def assert_markdown_round_trip(content, chunks):
    covered, rebuilt = 0, ""
    for chunk in chunks:
        start, end = markdown_range(content, chunk.locator)
        assert content[start:end] == chunk.text
        assert start <= covered < end
        rebuilt += content[covered:end]
        covered = end
    assert rebuilt == content


def assert_pdf_round_trip(artifact, chunks):
    blocks = {row["block_id"]: row for row in artifact["blocks"]}
    covered = {key: set() for key in blocks}
    for chunk in chunks:
        locator = chunk.locator
        slices = []
        for part in locator["parts"]:
            block = blocks[part["block_id"]]
            assert block["page"] == locator["page"]
            start, end = part["char_start"], part["char_end"]
            assert 0 <= start < end <= len(block["text"])
            slices.append(block["text"][start:end])
            covered[part["block_id"]].update(range(start, end))
        assert locator["joiner"].join(slices) == chunk.text
    assert all(covered[key] == set(range(len(row["text"])))
               for key, row in blocks.items() if row["text"].strip())


@pytest.mark.parametrize("newline,final", [("\n", True), ("\r\n", True), ("\n", False), ("\r\n", False)])
def test_markdown_overlap_keeps_every_character_and_original_line_ranges(newline, final):
    content = newline.join(["# One", "Alpha sentence. Beta sentence. Gamma sentence.",
                            "## Two", "中文内容。另一个条件。最后结论。", "tail"]) + (newline if final else "")
    chunks = chunk_markdown_candidate(content, TOKENS, max_tokens=30, overlap_tokens=7)
    assert_markdown_round_trip(content, chunks)
    ranges = [markdown_range(content, chunk.locator) for chunk in chunks]
    assert any(start < previous_end for (_, previous_end), (start, _) in zip(ranges, ranges[1:]))
    assert all(len(chunk.text) <= 30 for chunk in chunks)
    assert all(not ("One" in chunk.text and "Two" in chunk.text) for chunk in chunks)
    assert all("## Two" not in chunk.text for chunk in chunks if chunk.section_path == ["One"])


def test_stored_empty_headings_are_preserved_and_dynamic_prefix_is_budgeted():
    content = "# Stored as ordinary text\n" + "body " * 12
    chunks = chunk_markdown_candidate(content, TOKENS, headings=[], max_tokens=24,
                                      overlap_tokens=4, input_prefix="unused",
                                      prefix_for=lambda path: "PATH:" + "/".join(path))
    assert all(chunk.section_path == [] for chunk in chunks)
    assert all(TOKENS.count("PATH:" + chunk.text) <= 24 for chunk in chunks)
    assert_markdown_round_trip(content, chunks)


def test_variable_width_token_offsets_are_used_instead_of_character_estimates():
    tokenizer = WordTokenizer()
    content = "extraordinarily complicated identifiers here"
    chunks = chunk_markdown_candidate(content, tokenizer, max_tokens=3, overlap_tokens=1)
    assert any(len(chunk.text) > 12 for chunk in chunks)
    assert all(tokenizer.count(chunk.text) <= 3 for chunk in chunks)
    assert_markdown_round_trip(content, chunks)


def test_sentences_are_preferred_when_a_paragraph_exceeds_budget():
    content = "First fact. Second fact. Third fact. Fourth fact."
    chunks = chunk_markdown_candidate(content, TOKENS, max_tokens=28, overlap_tokens=5)
    assert chunks[0].text == "First fact. Second fact. "
    assert_markdown_round_trip(content, chunks)


def test_natural_boundary_is_recounted_instead_of_assuming_shorter_means_fewer_tokens():
    class BoundarySensitiveTokenizer(CodePointTokenizer):
        def count(self, text):
            # A deterministic stand-in for retokenizing at a new trailing edge.
            return len(text) + (30 if text.endswith(". ") else 0)

    content = "First fact. Second fact. Third fact. Fourth fact."
    tokenizer = BoundarySensitiveTokenizer()
    chunks = chunk_markdown_candidate(content, tokenizer, max_tokens=28, overlap_tokens=5)
    assert all(tokenizer.count(chunk.text) <= 28 for chunk in chunks)
    assert_markdown_round_trip(content, chunks)


@pytest.mark.parametrize("unit", ["```py\nx = 1\n```\n", "| a | b |\n| - | - |\n", "$$\nx + y\n$$\n"])
def test_fitting_code_tables_and_math_are_not_cut_for_packing_or_overlap(unit):
    content = "prose " * 4 + "\n\n" + unit + "\n" + "tail " * 8
    chunks = chunk_markdown_candidate(content, TOKENS, max_tokens=30, overlap_tokens=7)
    unit_start, unit_end = content.index(unit), content.index(unit) + len(unit)
    for chunk in chunks:
        start, end = markdown_range(content, chunk.locator)
        assert not unit_start < start < unit_end
        assert not unit_start < end < unit_end
    assert_markdown_round_trip(content, chunks)


@pytest.mark.parametrize("unit", ["```text\n" + "abcdefgh\n" * 10 + "```\n",
                                  "| a | b |\n| - | - |\n" + "| 1 | 2 |\n" * 10])
def test_oversized_code_and_tables_have_explicit_reconstructible_boundaries(unit):
    chunks = chunk_markdown_candidate(unit, TOKENS, max_tokens=24, overlap_tokens=5)
    assert len(chunks) > 2
    assert all(len(chunk.text) <= 24 for chunk in chunks)
    assert_markdown_round_trip(unit, chunks)


def test_a_single_oversized_line_uses_character_offsets_without_invented_fences():
    content = "```text\n" + "知识条件" * 30 + "\n```"
    chunks = chunk_markdown_candidate(content, TOKENS, max_tokens=20, overlap_tokens=3)
    assert any("char_start" in chunk.locator for chunk in chunks)
    assert_markdown_round_trip(content, chunks)


def test_pdf_combines_short_blocks_with_explicit_joiner_and_never_crosses_page_or_chapter():
    artifact = {
        "blocks": [
            {"block_id": "h1", "page": 1, "type": "heading", "text": "Chapter"},
            {"block_id": "a", "page": 1, "type": "text", "text": "first"},
            {"block_id": "b", "page": 1, "type": "text", "text": "second"},
            {"block_id": "c", "page": 2, "type": "text", "text": "new page"},
            {"block_id": "h2", "page": 2, "type": "heading", "text": "Other"},
            {"block_id": "d", "page": 2, "type": "text", "text": "last"},
        ],
        "headings": [{"block_id": "h1", "title": "Chapter", "level": 1},
                     {"block_id": "h2", "title": "Other", "level": 1}],
    }
    chunks = chunk_pdf_candidate(artifact, TOKENS, max_tokens=40, overlap_tokens=6)
    assert [chunk.text for chunk in chunks] == ["Chapter\n\nfirst\n\nsecond", "new page", "Other\n\nlast"]
    assert [chunk.section_path for chunk in chunks] == [["Chapter"], ["Chapter"], ["Other"]]
    assert_pdf_round_trip(artifact, chunks)


def test_pdf_overlap_keeps_all_parts_and_dynamic_prefix_within_budget():
    artifact = {
        "blocks": [{"block_id": key, "page": 1, "type": kind, "text": text}
                   for key, kind, text in [("h", "heading", "Title"),
                                           ("a", "text", "First fact. Second fact. Third fact."),
                                           ("b", "table", "| a | b |\n| 1 | 2 |\n" * 4),
                                           ("c", "text", "Ending condition." * 3)]],
        "headings": [{"block_id": "h", "title": "Title", "level": 1}],
    }
    chunks = chunk_pdf_candidate(artifact, TOKENS, max_tokens=32, overlap_tokens=6,
                                 prefix_for=lambda path: "/".join(path) + ":")
    assert all(len("Title:" + chunk.text) <= 32 for chunk in chunks)
    assert_pdf_round_trip(artifact, chunks)
    assert any(part["char_start"] > 0 for chunk in chunks for part in chunk.locator["parts"])


def test_duplicate_sibling_titles_do_not_merge_their_pdf_blocks():
    artifact = {"blocks": [{"block_id": key, "page": 1, "text": "Repeated"}
                           for key in ["h1", "h2"]],
                "headings": [{"block_id": key, "title": "Repeated", "level": 1}
                             for key in ["h1", "h2"]]}
    chunks = chunk_pdf_candidate(artifact, TOKENS)
    assert len(chunks) == 2
    assert_pdf_round_trip(artifact, chunks)


def test_overlapping_unicode_token_offsets_never_split_source_characters():
    class TwoTokensPerCharacter(CodePointTokenizer):
        def count(self, text):
            return 2 * len(text)

        def spans(self, text):
            return [span for span in super().spans(text) for _ in range(2)]

    content = "知识条件结论" * 4
    chunks = chunk_markdown_candidate(content, TwoTokensPerCharacter(), max_tokens=8, overlap_tokens=2)
    assert all(len(chunk.text) <= 4 for chunk in chunks)
    assert_markdown_round_trip(content, chunks)


@pytest.mark.parametrize("spans", [[(0, 99)], [(1, 2)], [(1, 2), (0, 1)], [(0, 1)]])
def test_invalid_or_incomplete_source_offsets_are_rejected(spans):
    class InvalidTokenizer(CodePointTokenizer):
        def spans(self, text):
            return spans

    with pytest.raises(ValueError, match="tokenizer spans"):
        chunk_markdown_candidate("ab", InvalidTokenizer())


@pytest.mark.parametrize("limit,overlap", [(0, 0), (True, 0), (10, -1), (10, 10), (10, True)])
def test_invalid_budgets_are_rejected(limit, overlap):
    with pytest.raises(ValueError):
        chunk_markdown_candidate("text", TOKENS, max_tokens=limit, overlap_tokens=overlap)
    with pytest.raises(ValueError):
        chunk_pdf_candidate({"blocks": [], "headings": []}, TOKENS, max_tokens=limit, overlap_tokens=overlap)


def test_empty_sources_and_exhausted_prefix_and_v2_compatibility():
    assert chunk_markdown_candidate(" \n", TOKENS) == []
    assert chunk_pdf_candidate({"blocks": [], "headings": []}, TOKENS) == []
    with pytest.raises(ValueError, match="prefix"):
        chunk_markdown_candidate("body", TOKENS, max_tokens=10, overlap_tokens=0, input_prefix="P" * 10)
    assert "structured-blocks-v2" in CHUNK_PROFILE
    assert chunk_markdown("body")[0].locator == {"line_start": 1, "line_end": 1}
    artifact = {"blocks": [{"block_id": "b", "page": 1, "text": "body"}], "headings": []}
    assert chunk_pdf(artifact)[0].locator == {"page": 1, "block_id": "b"}
