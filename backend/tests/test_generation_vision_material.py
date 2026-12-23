from copy import deepcopy
from hashlib import sha256

import pytest

from noodlekb.errors import KnowledgeError
from noodlekb.generation_contracts import canonical_hash
from noodlekb.generation_material import material_from_read
from noodlekb.generation_vision_material import checked_visual_page, enrich_visual_material, visual_page_input_hash

PROFILE = sha256(b"fixed visual model and renderer").hexdigest()
IMAGE = sha256(b"synthetic page pixels").hexdigest()


@pytest.fixture
def base():
    source = {
        "file_id": "file", "revision_id": "rev", "view_id": "view", "content_sha256": sha256(b"pdf").hexdigest(),
        "title": "Synthetic lecture", "page_count": 3, "relative_path": "lecture.pdf",
        "units": [{"unit_id": f"p{page}-b{page}", "kind": "text", "page": page, "text": f"Page {page}"}
                  for page in (1, 2, 3)],
        "visuals": [
            {"visual_id": "p2-v5", "page": 2, "type": "image", "caption": "Decorative logo"},
            {"visual_id": "p1-v3", "page": 1, "type": "chart", "caption": "A plot"},
            {"visual_id": "p1-v4", "page": 1, "type": "table", "caption": "A table"},
        ],
        "headings": [],
        "limitations": [],
    }
    return source | {"material_hash": canonical_hash(source)}


def observation(visual_id, *, status="interpreted", description="The first series rises.", reason=""):
    return dict(visual_id=visual_id, status=status, description=description, reason=reason)


def checkpoint(base, page, items):
    payload = {"page": page, "items": items}
    return {
        "input_sha256": visual_page_input_hash(base, page, IMAGE, PROFILE),
        "image_sha256": IMAGE,
        "image_ref": f"snapshots/{IMAGE}.png",
        "image_byte_size": 100,
        "payload_sha256": canonical_hash(payload),
        "payload": payload,
    }


@pytest.fixture
def records(base):
    return {
        "2": checkpoint(base, 2, [observation("p2-v5", status="reference_only", description="", reason="Logo.")]),
        "1": checkpoint(base, 1, [observation("p1-v4"), observation("p1-v3")]),
    }


def test_enrichment_preserves_original_and_adds_only_interpreted_units_in_source_order(base, records):
    original = deepcopy(base)
    material = enrich_visual_material(base, records, PROFILE)
    assert base == original
    assert [unit["unit_id"] for unit in material["units"]] == ["p1-b1", "p1-v3", "p1-v4", "p2-b2", "p3-b3"]
    assert material["units"][1] == {
        "unit_id": "p1-v3", "page": 1, "kind": "visual_evidence",
        "text": "[视觉模型解释，需与原图核对] The first series rises.",
    }
    assert material["visual_evidence"][1]["payload"]["items"][0]["reason"] == "Logo."
    assert "image_ref" not in material["visual_evidence"][0]
    assert material["source_material_hash"] == base["material_hash"]
    assert material["material_hash"] == canonical_hash({k: v for k, v in material.items() if k != "material_hash"})


def test_jsonb_object_order_does_not_change_enriched_material(base, records):
    def reversed_objects(value):
        if isinstance(value, dict):
            return {key: reversed_objects(item) for key, item in reversed(list(value.items()))}
        if isinstance(value, list):
            return [reversed_objects(item) for item in value]
        return value

    assert enrich_visual_material(base, records, PROFILE) == enrich_visual_material(
        reversed_objects(base), reversed_objects(records), PROFILE)


def test_failed_chart_is_a_frozen_reference_not_a_model_description(base, records):
    items = [observation("p1-v4"), observation("p1-v3", status="failed",
             description="Untrusted interpretation", reason="Unreadable")]
    records["1"] = checkpoint(base, 1, items)
    legacy = enrich_visual_material(base, records, PROFILE, allow_partial_visual_failure=True)
    result = enrich_visual_material(base, records, PROFILE, allow_partial_visual_failure=True,
                                    preserve_references=True)
    assert "reference_visuals" not in legacy
    assert result["reference_visuals"] == [base["visuals"][1]]
    assert result["units"] == legacy["units"] and result["visuals"] == legacy["visuals"]
    assert "Untrusted interpretation" not in repr(result["units"])
    assert result["material_hash"] != legacy["material_hash"]


@pytest.mark.parametrize("mode", ["missing_response", "failed_items"])
def test_mixed_pdf_recovers_one_uninterpreted_page_locator_and_replays(base, mode):
    from types import SimpleNamespace
    from noodlekb.generation_diagnostics import CLOSEOUT_DELIVERY_POLICY
    from noodlekb.generation_visuals import hydrate_visual_material, prepare_visual_material

    base["visuals"] = base["visuals"][1:]
    base["units"] = base["units"][1:]
    inputs = {"delivery_policy": CLOSEOUT_DELIVERY_POLICY, "allow_visual_cloud": True,
              "visual_profile_hash": PROFILE, "preserve_planned_blocks": True}
    ids = [v["visual_id"] for v in base["visuals"]]
    if mode == "failed_items":
        items = [observation(vid, status="failed", description="", reason="Unreadable") for vid in ids]
        record = checkpoint(base, 1, items) | {"image_ref": f"snapshots/{IMAGE}.generation-page.png"}
        progress = {"visual_pages": {"1": record}}
    else:
        progress = {"visual_degraded_pages": {"1": {"page": 1, "visual_ids": ids,
                                                  "code": "GENERATION_VISION_TIMEOUT"}}}
    service = SimpleNamespace(_snapshot_bytes=lambda _: b"synthetic page pixels")
    jobs = SimpleNamespace(change=lambda job_id, **update: progress.update(update["progress"]))
    generator = SimpleNamespace(service=service, jobs=jobs, vision_client=None)
    job = {"input": inputs, "progress": progress, "job_id": "replay"}
    result = prepare_visual_material(generator, job, "attempt", base)
    assert result["reference_visuals"] == base["visuals"] and not result["visuals"]
    placeholders = [u for u in result["units"] if u["page"] == 1]
    assert len(placeholders) == 1 and placeholders[0]["kind"] == "visual_reference"
    assert placeholders[0]["unit_id"] == ids[0] and "未经解读" in placeholders[0]["text"]
    assert hydrate_visual_material(service, base, inputs, progress) == result
    with pytest.raises(KnowledgeError, check=lambda e: e.code == "GENERATION_VISUAL_CLOUD_NOT_ALLOWED"):
        hydrate_visual_material(service, base, inputs | {"allow_visual_cloud": False}, progress)
    with pytest.raises(KnowledgeError, check=lambda e: e.code == "GENERATION_INVALID_VISUAL_EVIDENCE"):
        hydrate_visual_material(service, base | {"revision_id": "other"}, inputs, progress)


@pytest.mark.parametrize("mode", ["verification", "only_images", "forged_inventory"])
def test_reference_cannot_replace_requested_checks_or_a_whole_document(base, mode):
    base["visuals"] = base["visuals"][:1]
    base["units"] = [u for u in base["units"] if u["page"] != 2]
    entry = {"page": 2, "code": "GENERATION_VISION_TIMEOUT", "visual_ids": ["p2-v5"]}
    if mode == "verification":
        base["verification_pages"] = [2]
    elif mode == "only_images":
        base["units"] = []
        base["source_scope"] = {"page_start": 2, "page_end": 2}
    else:
        entry["visual_ids"] = ["wrong-page"]
    with pytest.raises(KnowledgeError) as error:
        enrich_visual_material(base, {}, PROFILE, degraded_pages={"2": entry},
                               allow_partial_visual_failure=True, preserve_references=True)
    assert error.value.code == ("GENERATION_PAGE_GAP" if mode == "only_images" else "GENERATION_INVALID_VISUAL_EVIDENCE")


@pytest.mark.parametrize("change", ["image", "profile", "view", "unit", "caption", "page"])
def test_visual_input_hash_binds_evidence_and_config(base, change):
    original = visual_page_input_hash(base, 1, IMAGE, PROFILE)
    image, profile, page = IMAGE, PROFILE, 1
    if change == "image":
        image = sha256(b"other pixels").hexdigest()
    elif change == "profile":
        profile = sha256(b"another model").hexdigest()
    elif change == "view":
        base["view_id"] = "another view"
    elif change == "unit":
        base["units"][0]["text"] = "changed"
    elif change == "caption":
        base["visuals"][1]["caption"] = "changed"
    else:
        page = 2
    assert visual_page_input_hash(base, page, image, profile) != original


@pytest.mark.parametrize("change", ["page", "wrong_id", "duplicate", "missing", "extra", "field",
    "source_protocol", "program_marker", "missing_description", "missing_reason"])
def test_visual_page_contract_rejects_unbound_or_malformed_output(base, records, change):
    payload = records["1"]["payload"]
    first = payload["items"][0]
    if change == "page":
        payload["page"] = 2
    elif change == "wrong_id":
        first["visual_id"] = "p2-v5"
    elif change == "duplicate":
        payload["items"][1]["visual_id"] = first["visual_id"]
    elif change == "missing":
        payload["items"].pop()
    elif change == "extra":
        payload["items"].append(observation("p1-v6"))
    elif change == "field":
        first["extra"] = "unexpected"
    elif change == "source_protocol":
        first["description"] = "NoOdLeKb://fake"
    elif change == "program_marker":
        first["reason"] = "<!-- NoOdLeKb-BlOcK:fake -->"
    elif change == "missing_description":
        first["description"] = " "
    else:
        first["status"] = "reference_only"
    with pytest.raises(KnowledgeError):
        checked_visual_page(payload, 1, [visual for visual in base["visuals"] if visual["page"] == 1])


@pytest.mark.parametrize("change,code", [
    ("failed", "GENERATION_VISUAL_EVIDENCE_REQUIRED"),
    ("missing", "GENERATION_VISUAL_EVIDENCE_REQUIRED"),
    ("extra", "GENERATION_VISUAL_EVIDENCE_REQUIRED"),
    ("result_hash", "GENERATION_INVALID_VISUAL_EVIDENCE"),
    ("input_hash", "GENERATION_INVALID_VISUAL_EVIDENCE"),
    ("unit_collision", "GENERATION_INVALID_VISUAL_EVIDENCE"),
])
def test_incomplete_or_tampered_records_cannot_become_material(base, records, change, code):
    if change == "failed":
        items = [observation("p1-v4"), observation("p1-v3", status="failed", description="", reason="Unreadable.")]
        records["1"] = checkpoint(base, 1, items)
        checked_visual_page(records["1"]["payload"], 1, base["visuals"][1:])
    elif change == "missing":
        del records["2"]
    elif change == "extra":
        records["3"] = records["2"]
    elif change == "result_hash":
        records["1"]["payload"]["items"][0]["description"] = "Unbound new output."
    elif change == "input_hash":
        records["1"]["input_sha256"] = IMAGE
    else:
        base["units"][0]["unit_id"] = "p1-v3"
    with pytest.raises(KnowledgeError, check=lambda error: error.code == code):
        enrich_visual_material(base, records, PROFILE)


def test_known_empty_legacy_material_keeps_hash_and_shape(base):
    del base["visuals"]
    base["material_hash"] = canonical_hash({key: value for key, value in base.items() if key != "material_hash"})
    assert enrich_visual_material(base, {}, None) is base
    base["visual_inventory_known"] = False
    with pytest.raises(KnowledgeError, check=lambda error: error.code == "GENERATION_VISUAL_INVENTORY_UNKNOWN"):
        enrich_visual_material(base, {}, None)


@pytest.mark.parametrize("status", ["interpreted", "reference_only"])
def test_pure_image_page_requires_interpreted_evidence(base, status):
    read = {key: base[key] for key in ("file_id", "revision_id", "view_id", "content_sha256")}
    read.update({
        "page_count": 2,
        "blocks": [{"block_id": "p1-b1", "type": "text", "page": 1, "text": "Page one."}],
        "visual_inventory_known": True,
        "visuals": [{"visual_id": "p2-v2", "type": "image", "page": 2, "caption": ""}],
    })
    options = {"title": base["title"], "relative_path": base["relative_path"]}
    with pytest.raises(KnowledgeError, check=lambda error: error.code == "GENERATION_PAGE_GAP"):
        material_from_read(read, **options)
    material = material_from_read(read, **options, allow_pending_visuals=True)
    assert [unit["page"] for unit in material["units"]] == [1]
    item = (observation("p2-v2") if status == "interpreted" else
            observation("p2-v2", status=status, description="", reason="Reference image."))
    checkpoints = {"2": checkpoint(material, 2, [item])}
    if status == "reference_only":
        with pytest.raises(KnowledgeError, check=lambda error: error.code == "GENERATION_PAGE_GAP"):
            enrich_visual_material(material, checkpoints, PROFILE)
    else:
        enriched = enrich_visual_material(material, checkpoints, PROFILE)
        assert [(unit["unit_id"], unit["page"], unit["kind"]) for unit in enriched["units"]] == [
            ("p1-b1", 1, "text"), ("p2-v2", 2, "visual_evidence"),
        ]


def test_requested_page_verification_cannot_be_reference_only(base, records):
    revised = deepcopy(base)
    revised["visuals"][0]["type"] = "page_verification"
    # The raw page context changed, so bind every record to the revised material.
    revised["material_hash"] = canonical_hash({k: v for k, v in revised.items() if k != "material_hash"})
    for page, record in records.items():
        record["input_sha256"] = visual_page_input_hash(revised, int(page), IMAGE, PROFILE)
    with pytest.raises(KnowledgeError) as error:
        enrich_visual_material(revised, records, PROFILE)
    assert error.value.code == "GENERATION_VISUAL_EVIDENCE_REQUIRED"


def test_title_icon_screen_requires_text_and_never_skips_a_requested_visual():
    from noodlekb.generation_vision_material import local_screened_pages, enrich_visual_material

    icon = {"type": "image", "page": 1, "visual_id": "v1", "bbox_candidate": [760, 40, 815, 112]}
    units = [{"page": 1, "unit_id": str(i), "kind": "heading" if not i else "text", "text": t}
             for i, t in enumerate(["Applications", "Search retrieves documents.", "Translation converts languages."])]
    base = {"page_count": 1, "units": units, "material_hash": "hash", "visuals": [icon]}
    assert not local_screened_pages(base)
    screened = local_screened_pages(base, title_icons=True)
    assert set(screened) == {"1"}
    assert enrich_visual_material(base, {}, "p", local_screened=screened, title_icons=True)["units"] == units
    for other in ({"verification_pages": [1]}, {"units": units[:1]},
                  {"units": units + [units[1] | {"kind": "equation"}]},
                  {"visuals": [icon | {"type": "chart"}]}, {"visuals": [icon | {"caption": "Plot"}]},
                  {"visuals": [icon | {"bbox_candidate": [100, 350, 450, 820]}]}):
        assert not local_screened_pages(base | other, title_icons=True)


def test_explicit_source_description_keeps_figure_without_pixel_claim():
    from noodlekb.generation_vision_material import source_described_pages, enrich_visual_material
    caption = "Image description: Water moves from the reservoir to the lower basin."
    image = {"visual_id":"diagram","type":"image","page":1,"caption":caption,"bbox_candidate":[10,20,800,850]}
    unit = {"unit_id":"alt","page":1,"kind":"image","text":caption}
    text = {"unit_id":"body","page":1,"kind":"text","text":"Water moves from the reservoir to the lower basin."}
    base = {"material_hash":"base", "page_count":1, "units":[unit,text], "visuals":[image]}
    source = source_described_pages(base)
    result = enrich_visual_material(base, {}, "profile", source_descriptions=source)
    assert result["visuals"] == [image]
    assert result["units"][-1]["kind"] == "source_figure_description"
    assert result["visual_evidence"][0]["source_description"]["unit_id"] == "alt"
    assert not source_described_pages(base | {"units":[unit]})
    for ambiguous in ([image, image | {"visual_id":"second"}],
                      [image | {"caption":"Reservoir."}], [image | {"type":"page_verification"}]):
        assert not source_described_pages(base | {"visuals":ambiguous})

