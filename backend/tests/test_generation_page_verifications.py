"""Selective PDF page checks bind job input without changing historical G1 reads."""

from copy import deepcopy

import pytest

from noodlekb.errors import KnowledgeError
from noodlekb.generation_contracts import canonical_hash
from noodlekb.generation_material import with_page_verifications
from noodlekb.note_models import NoteRevision
from noodlekb.notes import NoteService
from test_generation_vision_material import base
from test_generation_visual_flow import assert_fixed_visual_references, visual_generation
from test_note_generation import count
from test_pdf_ingest import pdf_service


@pytest.mark.parametrize("pages", [None, []])
def test_empty_verification_selection_preserves_legacy_material(base, pages):
    original = deepcopy(base)
    assert with_page_verifications(base, pages) is base
    assert base == original


@pytest.mark.parametrize("pages", [[0], [4], [2, 2], [True]])
def test_invalid_verification_pages_are_rejected(base, pages):
    with pytest.raises(KnowledgeError, check=lambda error: error.code == "GENERATION_VISUAL_PAGE_INVALID"):
        with_page_verifications(base, pages)


def test_verification_pages_add_distinct_evidence_and_bind_material_fingerprint(base):
    original = deepcopy(base)
    material = with_page_verifications(base, [3, 1])
    assert base == original
    assert material["verification_pages"] == [1, 3]
    assert material["visuals"][:len(base["visuals"])] == base["visuals"]
    added = material["visuals"][len(base["visuals"]):]
    assert [(item["visual_id"], item["page"], item["type"]) for item in added] == [
        ("p1-page-verification", 1, "page_verification"), ("p3-page-verification", 3, "page_verification"),
    ]
    assert len({item["visual_id"] for item in material["visuals"]}) == len(material["visuals"])
    assert material["units"] == base["units"]
    assert material["material_hash"] == canonical_hash({k: v for k, v in material.items() if k != "material_hash"})
    assert material["material_hash"] not in (base["material_hash"], with_page_verifications(base, [2])["material_hash"])
    assert material == with_page_verifications(base, [1, 3])


def test_job_checks_requested_page_and_preserves_fixed_source(visual_generation):
    service, source, _, vision, generator = visual_generation
    request = {"file_id": source["file_id"], "relative_path": "notes/verified.md",
               "idempotency_key": "advanced-verification", "allow_visual_cloud": True}
    pages = [3]
    job = generator.submit_pdf(**request, verification_pages=pages)
    assert job["input"]["verification_pages"] == [3]
    pages[:] = [4]
    with pytest.raises(KnowledgeError, check=lambda error: error.code == "IDEMPOTENCY_CONFLICT" and error.status == 409):
        generator.submit_pdf(**request, verification_pages=pages)
    assert generator.submit_pdf(**request, verification_pages=[3])["job_id"] == job["job_id"]
    assert vision.calls == []

    done = generator.run(job["job_id"])
    assert done["state"] == "COMPLETED", done
    assert done["input"]["verification_pages"] == [3]
    assert done["input"]["material_hash"] == job["input"]["material_hash"]
    assert vision.calls == [1, 2, 3]
    assert done["progress"]["visual_pages"]["3"]["payload"]["items"][0]["visual_id"] == "p3-page-verification"
    assert count(service.engine, NoteRevision) == 1

    saved = NoteService(service).read_note(done["result"]["note_id"])
    assert saved["source_revision_id"] == source["revision_id"]
    assert saved["source_view_id"] == source["view_id"]
    assert "Controlled interpretation of physical page 3." in saved["markdown"]
    assert_fixed_visual_references(service, source, saved)
