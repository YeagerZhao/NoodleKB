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


@pytest.mark.parametrize("status", ["interpreted", "failed", "reference_only"])
def test_damaged_fraction_prompts_one_page_check_not_an_illustration(base, status):
    from noodlekb.generation_material import damaged_formula_pages, with_formula_checks, writing_unit
    from noodlekb.generation_structure_cards import page_cards
    from noodlekb.generation_vision_material import enrich_visual_material, local_screened_pages
    from test_generation_vision_material import PROFILE, checkpoint, observation

    base["visuals"] = [{"visual_id": "p2-v1", "page": 2, "type": "table"}]
    base["units"][1:1] = [
        {"unit_id": "normal", "page": 1, "kind": "equation", "text": r"\frac{x}{y}"},
        {"unit_id": "code", "page": 1, "kind": "code", "text": r"\frac{}{y}"},
        {"unit_id": "eq", "page": 2, "kind": "equation", "text": r"\frac { }{y}\tag{7}"},
        {"unit_id": "eq2", "page": 2, "kind": "equation", "text": r"\dfrac{x_{i}}{}"},
        {"unit_id": "table", "page": 2, "kind": "table", "text": "<table><tr><td>4</td></tr></table>"}]
    assert set(local_screened_pages(base)) == {"2"}
    assert damaged_formula_pages(base) == [2]
    checked = with_formula_checks(base, [2])
    assert len(base["visuals"]) == 1 and not local_screened_pages(checked)
    assert checked["material_hash"] != base["material_hash"]
    assert with_formula_checks(base, []) is base
    assert checked["formula_screened_tables"]["2"]["unit_ids"] == ["table"]
    assert [v["type"] for v in checked["visuals"]] == ["formula_check"]
    items = [observation("p2-formula-check", status=status,
             description=r"\frac{x}{y}\tag{7}" if status == "interpreted" else "",
             reason="" if status == "interpreted" else "unreadable")]
    material = enrich_visual_material(checked, {"2": checkpoint(checked, 2, items)}, PROFILE,
                                      allow_partial_visual_failure=True)
    assert material["visuals"] == base["visuals"]
    assert material["units"] == base["units"]
    assert page_cards(base, base["units"]) == page_cards(material, material["units"])
    units = {u["unit_id"]: writing_unit(u, material) for u in material["units"]}
    assert units["table"] == next(u for u in base["units"] if u["unit_id"] == "table")
    assert units["normal"]["text"] == r"\frac{x}{y}"
    if status == "interpreted":
        assert all(r"\frac{x}{y}\tag{7}" in units[key]["text"] for key in ("eq", "eq2"))
    else:
        assert list(units.values()) == base["units"]


@pytest.mark.parametrize("reading,matched", [
    (r"w_i = \frac{a_i}{b_i} \tag{12}", True),
    ("w_i = a_i / b_i (12)", True),
    (r"v_i = \frac{a_i}{b_i} \tag{13}", False),
    (r"w_i = \frac{}{b_i} \tag{12}", False),
    ("unreadable", False),
])
def test_bound_formula_reading_is_shared_by_writer_and_reviewer(reading, matched):
    from noodlekb.generation_material import writing_unit
    from noodlekb.generation_workflow_v4 import review_excerpts

    raw = r"r_i = \frac{}{b_i}\tag{12}"
    unit = {"page": 2, "kind": "equation", "unit_id": "math", "text": raw}
    material = {"units": [unit], "formula_transcriptions": {"2": reading}}
    body = {"atom_key": "chapter", "blocks": [{"block_key": "section", "evidence_ids": ["math"]}]}
    result = writing_unit(unit, material)
    assert result["text"] == review_excerpts([body], material)[0]["text"]
    assert (raw not in result["text"]) == matched
    assert reading in result["text"] and unit["text"] == raw and result["unit_id"] == unit["unit_id"]


def test_unreadable_label_only_enriches_assigned_writing_evidence(base):
    from noodlekb.generation_material import damaged_text_pages, with_text_checks, writing_unit
    from noodlekb.generation_vision_material import enrich_visual_material
    from test_generation_vision_material import PROFILE, checkpoint, observation

    base["visuals"] = []
    base["units"][2:2] = [
        {"unit_id": "label", "page": 2, "kind": "text", "text": "gain ��"},
        {"unit_id": "other", "page": 2, "kind": "text", "text": "stable"},
        {"unit_id": "raw", "page": 3, "kind": "code", "text": "��"},
    ]
    assert damaged_text_pages(base) == [2]
    checked = with_text_checks(base, [2])
    with pytest.raises(KnowledgeError):
        with_text_checks(base, [1])
    row = observation("p2-text-check", description="gain 0.04")
    result = enrich_visual_material(checked, {"2": checkpoint(checked, 2, [row])}, PROFILE)
    assert result["units"] == base["units"] and not result["visuals"]
    used = [writing_unit(unit, result) for unit in result["units"]]
    assert [u["unit_id"] for u in used if "gain 0.04" in u["text"]] == ["label"]


def test_two_panel_caption_replaces_vision_only_for_proven_left_and_right(base):
    from noodlekb.generation_vision_material import source_described_pages

    base["visuals"] = [{"page": 2, "type": "image", "visual_id": k, "bbox_candidate": box}
                       for k, box in [("right", [510, 20, 970, 900]), ("left", [20, 20, 475, 935])]]
    caption = {"unit_id": "caption", "page": 2, "kind": "image",
               "text": "Left: Examples of the objects in each training class.\n"
                       "Right: Query images and the nearest samples from training."}
    base["units"].append(caption)
    panels = source_described_pages(base)["2"]["panels"]
    assert [(p["visual_id"], p["text"].split()[0]) for p in panels] == [("left", "Examples"), ("right", "Query")]
    base["visuals"][0]["bbox_candidate"][0] = 250
    assert not source_described_pages(base)
    base["visuals"][0]["bbox_candidate"][0] = 510
    caption["text"] = "Left: A.\nRight: B."
    assert not source_described_pages(base)
