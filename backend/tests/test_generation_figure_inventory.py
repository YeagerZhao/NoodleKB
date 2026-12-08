from noodlekb.generation_figure_inventory import numbered_caption_candidates


def test_caption_inventory_follows_pdf_pages_not_references_or_mineru():
    pages = [
        "Figure 1 shows the response.\r\n  Figure 1: Sweep response",
        "",
        "Fig. 2: Framed example, not necessarily an image\r\n"
        "Fig. 2: Duplicate extraction on the same page\n"
        "Table 1. Retrieval results\n"
        "\u56fe 3.2\uff1aLocal labels\r\n"
        "Text about Figure 17: it is not a caption",
        "Figure A2: Appendix summary\nTable 1: Continued",
    ]
    items = list(numbered_caption_candidates(pages))
    assert [(x["id"], x["page"]) for x in items] == [
        ("figure:1", 1), ("figure:2", 3), ("table:1", 3), ("figure:3.2", 3),
        ("figure:A2", 4), ("table:1", 4),
    ]
