"""Book-parent integration in the explicitly isolated PostgreSQL fixture."""
from noodlekb.access import OWNER
from noodlekb.errors import KnowledgeError
from noodlekb.generation import GenerationService
from noodlekb import generation_book_runner as books
from noodlekb.generation_document_plan import document_output_preview
from noodlekb.generation_material import read_pdf_material
from noodlekb.note_models import NoteOperation, NoteRevision
from noodlekb.notes import NoteService
from test_note_generation import count
from test_pdf_ingest import FakeParser, complete, pdf_service
from test_section_generation import SectionModel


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
    def fail_second_once(g,parent_id,inputs,chapter,material):
        if chapter["output_id"]=="chapter-002":
            raise KnowledgeError("GENERATION_ANSWER_TIMEOUT","controlled",502)
        return actual(g,parent_id,inputs,chapter,material)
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
