from noodlekb.generation_document_plan import document_output_preview


def make(title, headings=(), units=(), pages=20):
    return dict(file_id="file", revision_id="rev", view_id="view", material_hash="material",
                title=title, page_count=pages, units=list(units),
                headings=[dict(page=p, title=t, level=l) for p, t, l in headings])


def test_lecture_is_one_full_note_and_stable():
    m = make("Lecture 1: SVM")
    result = document_output_preview(m)
    assert result["document_kind"] == "lecture"
    assert result["state"] == "PLANNED"
    assert result["outputs"][0]["end_page"] == 20
    assert document_output_preview(m) == result
    assert document_output_preview(m | {"revision_id": "another"})["preview_hash"] != result["preview_hash"]


def test_paper_uses_body_and_reference_signals():
    m = make("Position in Context", [(4, "2 Experimental Setup", 1), (18, "References", 1)],
             [{"page": 1, "text": "Abstract: This paper evaluates long context."}])
    assert document_output_preview(m)["document_kind"] == "paper"
    assert len(document_output_preview(m)["outputs"]) == 1


def test_book_uses_physical_body_headings_not_printed_toc():
    m = make("A Handbook", [(2, "Contents", 1), (2, "1 Basics .... 101", 1),
                           (3, "2 Systems .... 108", 1), (4, "1 Basics", 1),
                           (7, "1.1 Details", 2), (11, "2 Systems", 1), (18, "Appendix", 1)])
    p = document_output_preview(m)
    assert (p["document_kind"], p["state"]) == ("book", "NEEDS_CONFIRMATION")
    assert [(o["start_page"], o["end_page"]) for o in p["outputs"]] == [(4, 10), (11, 17)]
    assert p["pending_ranges"] == [
        {"start_page": 1, "end_page": 3, "reason": "front_matter"},
        {"start_page": 18, "end_page": 20, "reason": "back_matter"}]


def test_unknown_and_conflicting_type_are_not_silently_routed():
    assert document_output_preview(make("Untitled"))["document_kind"] is None
    m = make("Lecture slides", [(1, "Abstract", 1), (4, "Methods", 1), (18, "References", 1)])
    assert document_output_preview(m)["reason"] == "conflicting_type_signals"
    assert document_output_preview(m, "paper")["document_kind"] == "paper"


def test_bookmark_preview_and_inventory_do_not_overlap_even_during_close(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    import pypdfium2
    from noodlekb.generation_document_plan import bookmark_chapter_headings
    from noodlekb.generation_figure_inventory import numbered_pdf_inventory

    closing, release, attempted, opened = (Event() for _ in range(4))

    class Document:
        def __init__(self, data):
            self.data = data
            if data == b"inventory":
                opened.set()

        def __len__(self):
            return 0

        def close(self):
            if self.data == b"preview":
                closing.set()
                assert release.wait(5)

    def inventory():
        attempted.set()
        return numbered_pdf_inventory(b"inventory")

    monkeypatch.setattr(pypdfium2, "PdfDocument", Document)
    with ThreadPoolExecutor(max_workers=2) as pool:
        preview = pool.submit(bookmark_chapter_headings, b"preview", 1)
        try:
            assert closing.wait(3)
            other = pool.submit(inventory)
            assert attempted.wait(3)
            assert not opened.wait(0.1)
        finally:
            release.set()
        assert preview.result() == []
        assert other.result()["page_count"] == 0 and opened.is_set()


def test_missing_chapter_never_fabricated():
    m = make("Book", [(3, "Chapter 1 Basics", 1), (14, "Chapter 3 Details", 1)])
    p = document_output_preview(m, "book")
    assert p["reason"] == "ambiguous_chapter_anchors"
    assert not p["outputs"]
    assert [c["chapter_number"] for c in p["chapter_candidates"]] == [1, 3]




def test_preview_http_without_database_or_provider(monkeypatch):
    from types import SimpleNamespace

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from noodlekb.access import OWNER
    from noodlekb.generation_api import install_generation_routes
    from noodlekb import generation_api

    app = FastAPI()
    app.state.generation = SimpleNamespace(service=object())
    observed = []

    def read(service, source, *, actor, allow_pending_visuals):
        observed.append((service, source, actor, allow_pending_visuals))
        return make("Lecture 1")

    monkeypatch.setattr(generation_api, "read_pdf_material", read)
    install_generation_routes(app, lambda: OWNER, lambda: None)
    with TestClient(app) as client:
        result = client.post("/v1/note-generation/preview", json={"source_file_id": "paper-1"})
        assert result.status_code == 200, result.text
        assert result.headers["cache-control"] == "no-store"
        assert result.json()["document_kind"] == "lecture"
        invalid = client.post("/v1/note-generation/preview",
                              json={"source_file_id": "paper-1", "document_kind": "video"})
        assert invalid.status_code == 422
    assert observed == [(app.state.generation.service, "paper-1", OWNER, True)]


def test_frozen_book_plan_validates_full_physical_scope():
    from noodlekb.generation_book_plan import freeze_book_output_plan
    p = document_output_preview(make("Book", [(3,"Chapter 1 Basics",1),(11,"Chapter 2 Details",1)]), "book")
    rows = [{"title": x["title"], "start_page": x["start_page"], "end_page": x["end_page"]} for x in p["outputs"]]
    excluded = [{"start_page":1,"end_page":2,"reason":"Title and contents"}]
    plan = freeze_book_output_plan(p, p["preview_hash"], rows, excluded)
    assert plan["source"] == p["source"]
    assert plan["outputs"][1]["start_page"] == 11
    assert freeze_book_output_plan(p,p["preview_hash"],rows,excluded) == plan


def test_frozen_book_plan_denies_stale_previews_and_incomplete_or_overlapping_scope():
    import pytest
    from noodlekb.errors import KnowledgeError
    from noodlekb.generation_book_plan import freeze_book_output_plan
    p = document_output_preview(make("Book", [(3,"Chapter 1 Basics",1),(11,"Chapter 2 Details",1)]), "book")
    rows = [{"title": x["title"], "start_page": x["start_page"], "end_page": x["end_page"]} for x in p["outputs"]]
    excluded = [{"start_page":1,"end_page":2,"reason":"Title and contents"}]
    for preview,h,outputs,omissions in ((p,"stale",rows,excluded),(p,p["preview_hash"],rows,[]),
            (p,p["preview_hash"],[rows[0]|{"end_page":11},rows[1]],excluded),
            (p|{"source":p["source"]|{"revision_id":"another"}},p["preview_hash"],rows,excluded)):
        with pytest.raises(KnowledgeError):
            freeze_book_output_plan(preview,h,outputs,omissions)


def test_chapter_material_keeps_fixed_pdf_and_physical_citations():
    from noodlekb.generation_book_plan import chapter_material
    from noodlekb.generation_contracts import canonical_hash
    source=make("Book",[(3,"Chapter 1",1),(11,"Chapter 2",1)],[
        {"page":3,"unit_id":"p3-1","text":"First"},
        {"page":11,"unit_id":"p11-1","text":"Second"}])
    source["visuals"]=[{"page":5,"visual_id":"first"},{"page":12,"visual_id":"second"}]
    source["verification_pages"]=[5,12]
    scoped=chapter_material(source,{"page_start":11,"page_end":20})
    assert scoped["page_count"]==20 and scoped["revision_id"]==source["revision_id"]
    assert [entry["page"] for entry in scoped["units"]]==[11]
    assert scoped["verification_pages"]==[12] and scoped["visuals"]==[source["visuals"][1]]
    assert scoped["material_hash"]==canonical_hash({k:v for k,v in scoped.items() if k!="material_hash"})
    assert source["units"][0]["page"]==3 and "source_scope" not in source
