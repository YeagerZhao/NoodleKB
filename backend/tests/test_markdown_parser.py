import pytest

from noodlekb.service import parse_markdown


def test_nested_headings_have_source_line_ranges():
    title, headings, status = parse_markdown(
        "# Book\nintro\n## One\nbody\n### Detail\nmore\n## Two\nend\n", "fallback"
    )
    assert title == "Book" and status == "PARSED"
    assert [(row["title"], row["line_start"], row["line_end"]) for row in headings] == [
        ("Book", 1, 8), ("One", 3, 6), ("Detail", 5, 6), ("Two", 7, 8)
    ]
    assert headings[2]["section_path"] == ["Book", "One", "Detail"]


@pytest.mark.parametrize("fence", ["```", "~~~"])
def test_fenced_code_does_not_create_headings(fence):
    _, headings, _ = parse_markdown(f"{fence}\n# Code\n{fence}\n# Real\n", "fallback")
    assert [(row["title"], row["line_start"]) for row in headings] == [("Real", 4)]


def test_inline_backticks_at_line_start_do_not_hide_later_headings():
    _, headings, _ = parse_markdown("# Before\n```inline```\n## After\nbody\n", "fallback")
    assert [row["title"] for row in headings] == ["Before", "After"]
    assert headings[1]["section_path"] == ["Before", "After"]
    assert headings[1]["line_start"] == 3 and headings[1]["line_end"] == 4
