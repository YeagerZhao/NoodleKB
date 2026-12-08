"""A pure image page without an interpretation remains retryable."""

from noodlekb.generation import GenerationService
from noodlekb.note_models import NoteRevision
from noodlekb.notes import NoteService
from test_generation_visual_flow import FakeVision, VisualParser, assert_fixed_visual_references, submit
from test_note_generation import count
from test_pdf_ingest import complete, pdf_service
from test_section_generation import SectionModel


class ImagePageParser(VisualParser):
    def download(self, url, page_count, policy):
        artifact = super().download(url, page_count, policy)
        for field in ("blocks", "headings"):
            artifact[field] = [item for item in artifact[field] if item["page"] != 2]
        return artifact


class ImagePageVision(FakeVision):
    def __init__(self):
        super().__init__()
        self.reference_only = True

    def describe(self, page, visuals, page_text, image, *, before_send):
        if page != 2:
            return super().describe(page, visuals, page_text, image, before_send=before_send)
        assert before_send() is not False
        assert not page_text and image.startswith(b"\x89PNG\r\n\x1a\n")
        assert len(visuals) == 1 and visuals[0]["page"] == page
        self.calls.append(page)
        self.last_call = {"operation": "vision", "usage": {"total_tokens": 10}}
        return {"page": page, "items": [{
            "visual_id": visuals[0]["visual_id"],
            "status": "reference_only" if self.reference_only else "interpreted",
            "description": "" if self.reference_only else "Controlled interpretation of the pure image page.",
            "reason": "The first response supplied no interpretation." if self.reference_only else "",
        }]}


def test_pure_image_page_reference_only_fails_and_retries_locally(pdf_service):
    service, _, _ = pdf_service
    source = complete(service, ImagePageParser(), service.sync_pdf("book.pdf", allow_cloud=True)["job_id"])
    assert source["page_count"] == 4
    read = service.read_revision(source["file_id"], revision_id=source["revision_id"], view_id=source["view_id"], page=2)
    assert read["blocks"] == [] and len(read["visuals"]) == 1
    text, vision = SectionModel(), ImagePageVision()
    generator = GenerationService(service, text, vision_client=vision, allow_vision_cloud=True)
    job_id = submit(generator, source)["job_id"]

    failed = generator.run(job_id)
    assert failed["state"] == "FAILED" and failed["error_code"] == "GENERATION_PAGE_GAP", failed
    assert set(failed["progress"]["visual_pages"]) == {"1"}
    assert failed["progress"]["visual_failures"]["2"]["code"] == "GENERATION_PAGE_GAP"
    assert failed["progress"].get("plan") is None
    assert count(service.engine, NoteRevision) == 0
    assert vision.calls == [1, 2] and text.calls == []

    vision.reference_only = False
    generator.resume(job_id)
    done = generator.run(job_id)
    assert done["state"] == "COMPLETED", done
    assert vision.calls == [1, 2, 2]
    assert done["progress"]["visual_pages"]["1"] == failed["progress"]["visual_pages"]["1"]
    assert done["progress"]["visual_pages"]["2"]["payload"]["items"][0]["status"] == "interpreted"
    assert count(service.engine, NoteRevision) == 1
    saved = NoteService(service).read_note(done["result"]["note_id"])
    assert "Controlled interpretation of the pure image page." in saved["markdown"]
    assert_fixed_visual_references(service, source, saved)
