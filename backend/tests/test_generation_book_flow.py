"""Book-parent integration in the explicitly isolated PostgreSQL fixture."""
from fastapi.testclient import TestClient
import pytest

from noodlekb.access import OWNER
from noodlekb.errors import KnowledgeError
from noodlekb.generation import GenerationService
from noodlekb import generation_book_runner as books
from noodlekb.generation_document_plan import document_output_preview
from noodlekb.generation_material import read_pdf_material
from noodlekb.note_models import NoteOperation, NoteRevision
from noodlekb.notes import NoteService
from test_generation_api import source_pdf
from test_generation_visual_flow import VisualParser
from test_note_generation import count
from test_pdf_ingest import FakeParser, complete, pdf_service
from test_read_access import OWNER_KEY, app_for, create_client
from test_section_generation import SectionModel
from test_workbench_session import ORIGIN, OTHER, SAME, SESSION, login


def test_excluded_illustrations_do_not_require_or_grant_visual_permission(pdf_service):
    service, _, _ = pdf_service
    source = complete(service, VisualParser(), service.sync_pdf("book.pdf", allow_cloud=True)["job_id"])
    file_id = source["file_id"]
    material = read_pdf_material(service, file_id, allow_pending_visuals=True)
    assert {row["page"] for row in material["visuals"]} == {1, 2}
    digest = document_output_preview(material, "book")["preview_hash"]
    generator = GenerationService(service, SectionModel())
    outputs = [{"title": "First", "start_page": 3, "end_page": 3},
               {"title": "Second", "start_page": 4, "end_page": 4}]
    with pytest.raises(KnowledgeError) as denied:
        books.submit_book(generator, file_id, "notes/book", "all", digest,
                          [outputs[0] | {"start_page": 1}, outputs[1]], [], actor=OWNER)
    assert denied.value.code == "GENERATION_VISUAL_CLOUD_NOT_ALLOWED"
    parent = books.submit_book(generator, file_id, "notes/book", "text", digest, outputs,
                               [{"start_page": 1, "end_page": 2, "reason": "Cover"}], actor=OWNER)
    assert not parent["input"].get("allow_visual_cloud")
    done = generator.run(parent["job_id"])
    assert done["state"] == "COMPLETED" and books.book_progress(done)["saved"] == 2


def test_book_parent_partial_then_resume_reuses_published_chapter(pdf_service,monkeypatch):
    service,_,_=pdf_service
    source=complete(service,FakeParser(),service.sync_pdf("book.pdf",allow_cloud=True)["job_id"])
    file_id=source["file_id"]
    base=read_pdf_material(service,file_id)
    preview=document_output_preview(base,"book")
    generator=GenerationService(service,SectionModel())
    page_count=base["page_count"]
    outputs=[dict(title="First",start_page=1,end_page=1),
             dict(title="Second",start_page=2,end_page=page_count)]
    parent=books.submit_book(generator,file_id,"notes/book","test-book",preview["preview_hash"],outputs,[],actor=OWNER)
    actual=books._ensure_chapter
    def fail_second_once(g,parent_id,inputs,chapter,material,**kwargs):
        if chapter["output_id"]=="chapter-002":
            raise KnowledgeError("GENERATION_ANSWER_TIMEOUT","controlled",502)
        return actual(g,parent_id,inputs,chapter,material,**kwargs)
    monkeypatch.setattr(books,"_ensure_chapter",fail_second_once)
    first=generator.run(parent["job_id"])
    assert first["state"]=="FAILED",first
    assert first["result"]["status"]=="partial",first
    first_result=first["result"]["chapters"]["chapter-001"]["result"]
    assert count(service.engine,NoteRevision)==1
    monkeypatch.setattr(books,"_ensure_chapter",actual)
    generator.resume(parent["job_id"])
    done=generator.run(parent["job_id"])
    assert done["state"]=="COMPLETED",done
    assert done["result"]["chapters"]["chapter-001"]["result"]==first_result
    assert count(service.engine,NoteRevision)==count(service.engine,NoteOperation)==2
    first_note=NoteService(service).read_note(first_result["note_id"])
    second_note=NoteService(service).read_note(done["result"]["chapters"]["chapter-002"]["result"]["note_id"])
    assert first_note["source_scope"]=={"page_start":1,"page_end":1}
    assert second_note["source_scope"]=={"page_start":2,"page_end":page_count}
    assert first_note["source_revision_id"]==second_note["source_revision_id"]==source["revision_id"]
    assert "?page=2" not in first_note["markdown"] and "?page=1" not in second_note["markdown"]


@pytest.mark.parametrize("failure", ["GENERATION_ANSWER_TIMEOUT", "GENERATION_DRAFT_NOT_READY"])
def test_browser_book_permissions_recovery_and_individual_receipts(database, roots, failure):
    route = "/v1/note-generation"
    history = "/v1/workbench/generation-history"
    observed = []

    class InterruptFirst(SectionModel):
        def plan(self, material, before_send):
            observed.append(client.get(task).json())
            if len(observed) == 1:
                raise KnowledgeError(failure, "controlled", 502)
            return super().plan(material, before_send)

    with TestClient(app_for(database, roots), base_url=ORIGIN) as client:
        source = source_pdf(client, roots)
        generator = client.app.state.generation
        generator.model = InterruptFirst()
        reader = create_client(client, "book-reader")["Authorization"][7:]
        assert login(client, OWNER_KEY).status_code == 200
        preview = client.post(route + "/preview", headers=SAME, json={
            "source_file_id": source["file_id"], "document_kind": "book"}).json()
        body = {"source_file_id": source["file_id"], "output_dir": "notes/book",
                "idempotency_key": "browser-book", "preview_hash": preview["preview_hash"],
                "outputs": [{"title": "First", "start_page": 1, "end_page": 1},
                            {"title": "Second", "start_page": 2, "end_page": preview["page_count"]}],
                "exclusions": [], "allow_visual_cloud": True}

        def submit(**changes):
            return client.post(route + "/book", json=body | changes, headers=SAME)

        assert submit().json()["code"] == "WEB_CLOUD_DISABLED"
        assert client.put(SESSION + "/models", headers=SAME, json={"cloud": True}).status_code == 200
        assert client.post(route + "/book", json=body, headers=OTHER).status_code == 403
        assert submit(preview_hash="a" * 64).json()["code"] == "GENERATION_PREVIEW_CHANGED"
        assert submit(exclusions=[{"start_page": 1, "end_page": 1, "reason": "overlap"}]
                      ).json()["code"] == "GENERATION_BOOK_SCOPE_INVALID"
        assert client.get(history).json() == []
        accepted = submit()
        assert accepted.status_code == 202 and accepted.json()["book"]["saved"] == 0
        job_id = accepted.json()["job_id"]
        task = route + "/" + job_id
        assert submit().json()["job_id"] == job_id
        assert submit(output_dir="notes/other").status_code == 409
        assert client.get(route, params={"idempotency_key": "browser-book"}).json()["job_id"] == job_id

        generator.run(job_id)
        assert observed[0]["book"]["chapters"][0]["state"] == "RUNNING"
        assert observed[0]["timing"]["active"] == "plan"
        partial = client.get(task).json()
        assert partial["state"] == "FAILED" and partial["book"]["saved"] == 1
        failed, saved = partial["book"]["chapters"]
        assert failed["error_code"] == failure and "note_id" not in failed
        assert saved["note_id"] and saved["revision_id"]
        assert [row["book"] for row in client.get(history).json()] == [{"total": 2, "saved": 1}]
        original = partial["result"]["chapters"]["chapter-001"]["job_id"]
        params = {}
        if failure == "GENERATION_DRAFT_NOT_READY":
            assert client.post(task + "/resume", headers=SAME).status_code == 409
            assert client.post(task + "/resume?restart_blocked=" + "0" * 64, headers=SAME).status_code == 409
            params["restart_blocked"] = partial["book"]["restart_blocked"]
        assert client.post(task + "/resume", headers=SAME, params=params).json()["book"]["saved"] == 1
        if params:
            assert client.post(task + "/resume", headers=SAME, params=params).status_code == 409
        generator.run(job_id)
        assert len(observed) == 3 and observed[-1]["book"]["chapters"][1] == saved
        complete = client.get(task).json()
        current = complete["result"]["chapters"]["chapter-001"]["job_id"]
        assert (current != original) == bool(params)
        if params:
            assert generator.jobs.get(original)["state"] == "FAILED"
        assert complete["state"] == "COMPLETED" and complete["book"]["saved"] == 2
        assert [row["job_id"] for row in client.get(history).json()] == [job_id]
        for chapter in complete["book"]["chapters"]:
            note = client.get("/v1/notes/" + chapter["note_id"]).json()
            assert note["revision_id"] == chapter["revision_id"]
            assert note["source_revision_id"] == source["revision_id"]
            assert note["source_scope"] == {"page_start": chapter["start_page"], "page_end": chapter["end_page"]}
        assert count(generator.service.engine, NoteRevision) == 2
        assert login(client, reader).status_code == 200
        assert submit().status_code == client.get(task).status_code == client.get(history).status_code == 403
