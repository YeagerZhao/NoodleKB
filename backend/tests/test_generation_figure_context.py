"""A valid image file may still omit a diagram's neighboring panels."""
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from noodlekb import generation_managed_figures as figures
from noodlekb.generation_figure_delivery import DISPLAY_POLICY, assemble_figure_layout, crop_original, freeze_delivery


@pytest.mark.parametrize("second_page, second_box, full_page", [
    (1, [510, 508, 920, 750], True),   # two adjacent outputs
    (1, [130, 503, 450, 720], False),  # nested detection of one table
    (1, [510, 680, 920, 850], False),  # separate row
    (2, [510, 508, 920, 750], False),  # different physical page
])
def test_preserve_diagram_and_adjacent_tables(monkeypatch, second_page, second_box, full_page):
    root = Path(__file__).resolve().parents[2] / "evals/fixtures/g0"
    raw = (root / "source/reading-guide.pdf").read_bytes()
    service = SimpleNamespace(knowledge_root=root, data_root=root / "data",
                              _save_snapshot=lambda data, digest, ext: f"snapshots/{digest}{ext}")
    monkeypatch.setattr(figures, "read_pdf_snapshot", lambda *_: raw)
    crop = crop_original(raw, 1, [0.2, 0.1, 0.8, 0.5])
    monkeypatch.setattr("noodlekb.parsing.pdf_assets.save_image", lambda *_: (crop, None))
    material = {"file_id": "f", "view_id": "v", "revision_id": "r", "material_hash": "m",
                "content_sha256": sha256(raw).hexdigest(), "visuals": [
                    {"visual_id": "diagram", "page": 1, "type": "image", "bbox_candidate": [200, 100, 800, 500]},
                    {"visual_id": "left", "page": 1, "type": "table", "bbox_candidate": [80, 502, 470, 750]},
                    {"visual_id": "right", "page": second_page, "type": "table", "bbox_candidate": second_box},
                ]}
    rendered = {"markdown": "<!-- noodlekb-block:s/a/b -->\n\nTwo outcomes.\n\n"
                            "<!-- noodlekb-figure:single:diagram -->\n\n"}
    atoms = [{"atom_key": "a", "blocks": [{"block_key": "b", "evidence_ids": ["diagram"]}]}]
    inputs = {"document_kind": "lecture", "figure_crop_policy": "fixed-page-region-v1",
              "grouped_figure_displays": True}
    # The local parse crop is usable without a remote parser.
    result = figures.prepare_managed_note(service, None, rendered, inputs, {"sections": []},
                                          atoms, material, job_id="test", target="notes/test.md")
    item, = result["prepared"]["prepared"]["figures"]
    assert item["id"] == "diagram" and item["page"] == 1
    assert item["asset"]["sha256"] == sha256(crop_original(raw, 1) if full_page else crop).hexdigest()
    assert "Two outcomes.\n\n![" in result["prepared"]["preview"]


@pytest.mark.parametrize("caption, expected", [
    ("图 2 — ReLU 激活函数", "图 2 — ReLU 激活函数"),
    ("<sup>\ufffd</sup> \ufffd", "原文图示（PDF 第 2 页）"),
])
def test_image_caption_fallback_retains_the_bound_figure(caption, expected):
    visual = {"visual_id": "chart", "type": "image", "page": 2, "caption": caption}
    rendered = {"markdown": "<!-- noodlekb-block:s/a/b -->\n\nActivation.\n\n"
                            "<!-- noodlekb-figure:single:chart -->\n\n"}
    atoms = [{"atom_key": "a", "blocks": [{"block_key": "b", "evidence_ids": ["chart"]}]}]
    inputs = {"document_kind": "lecture", "delivery_policy": figures.CLOSEOUT_DELIVERY_POLICY,
              "grouped_figure_displays": True}
    assert figures._figure_alt(visual, inputs) == caption  # Previously frozen job.
    inputs["clean_reading_labels"] = True
    text, placed, *_ = figures._review_plan(
        rendered, inputs, {"sections": []}, atoms, {"visuals": [visual]}, b"")
    item, = placed
    assert item["visual_id"] == "chart" and visual["caption"] == caption
    assert item["alt"] == expected and "Activation." in text


@pytest.mark.parametrize("record", [
    {"degraded_page": {"visual_ids": ["unread"]}},
    {"payload": {"items": [{"visual_id": "unread", "status": "failed"},
                            {"visual_id": "plot", "status": "interpreted"}]}},
])
def test_explicit_figure_marker_does_not_hide_a_failed_reading(record):
    ids = ["unread", "plot"]
    visuals = [{"visual_id": key, "type": "image", "page": 3, "caption": "Data"} for key in ids]
    rendered = {"markdown": "<!-- noodlekb-block:s/a/b -->\n\nPanel.\n\n"
                            "<!-- noodlekb-figure:single:unread -->\n\nAnother panel.\n\n"
                            "<!-- noodlekb-figure:single:plot -->\n\n"}
    atoms = [{"atom_key": "a", "blocks": [{"block_key": "b", "evidence_ids": ids}]}]
    inputs = {"document_kind": "lecture", "delivery_policy": figures.CLOSEOUT_DELIVERY_POLICY,
              "grouped_figure_displays": True}
    material = {"visuals": visuals, "visual_evidence": [dict(record, page=3)]}
    for enabled in (False, True):
        inputs["clean_reading_labels"] = enabled
        _, placed, *_ = figures._review_plan(rendered, inputs, {"sections": []}, atoms, material, b"")
        assert [row["id"] for row in placed] == ids
        assert placed[0]["alt"] == ("原图供核对（PDF 第 3 页，图意未核实）" if enabled else "Data")
        assert placed[1]["alt"] == "Data"


def test_failed_visual_uses_original_crop_only_at_a_matching_source_block(monkeypatch):
    root = Path(__file__).resolve().parents[2] / "evals/fixtures/g0"
    raw = (root / "source/reading-guide.pdf").read_bytes()
    service = SimpleNamespace(knowledge_root=root, data_root=root / "data",
                              _save_snapshot=lambda data, digest, ext: f"snapshots/{digest}{ext}")
    monkeypatch.setattr(figures, "read_pdf_snapshot", lambda *_: raw)
    crop = crop_original(raw, 1, [0.2, 0.1, 0.8, 0.5])
    monkeypatch.setattr("noodlekb.parsing.pdf_assets.save_image", lambda *_: (crop, None))
    material = {"file_id": "f", "view_id": "v", "revision_id": "r", "material_hash": "m",
                "content_sha256": sha256(raw).hexdigest(), "visuals": [],
                "units": [{"unit_id": "caption", "page": 1, "kind": "text"}],
                "reference_visuals": [{"visual_id": "chart", "page": 1, "type": "image",
                                       "bbox_candidate": [200, 100, 800, 500]}]}
    rendered = {"markdown": "Two outcomes.\n\nA different example.\n"}
    atoms = [{"atom_key": "a", "blocks": [
        {"block_key": "b", "evidence_ids": ["caption"], "markdown": "Two outcomes."},
        {"block_key": "next", "evidence_ids": ["other"], "markdown": "A different example."}]}]
    inputs = {"document_kind": "lecture", "figure_crop_policy": "fixed-page-region-v1",
              "grouped_figure_displays": True, "preserve_planned_blocks": True, "retain_readable_sections": True,
              "delivery_policy": figures.CLOSEOUT_DELIVERY_POLICY}
    result = figures.prepare_managed_note(service, object(), rendered, inputs, {"sections": []},
                                          atoms, material, job_id="test", target="notes/test.md")
    item, = result["prepared"]["prepared"]["figures"]
    assert item["asset"]["sha256"] == sha256(crop).hexdigest()
    assert "Two outcomes.\n\n![原图供核对" in result["prepared"]["preview"]
    atoms[0]["blocks"][1]["evidence_ids"] = ["caption"]
    _, placed, _, _, skipped, *_ = figures._review_plan(rendered, inputs, {"sections": []}, atoms, material, raw)
    assert not placed and skipped[0]["id"] == "chart"


def test_two_source_panels_share_a_crop_without_losing_their_evidence():
    catalog = {
        "a": {"visual_id": "a", "type": "image", "page": 1, "bbox_candidate": [50, 200, 480, 680]},
        "b": {"visual_id": "b", "type": "image", "page": 1, "bbox_candidate": [520, 210, 985, 710]},
    }
    evidence = [{"page": 1, "source_description": {"panels": [{"visual_id": key} for key in catalog]}}]
    single = [{"id": "b", "visual_id": "b", "page": 1}]
    figures._group_lecture_figures(single, catalog, evidence)
    assert [item["id"] for item in single] == ["b"]
    assert single[0]["box"] == [0.04, 0.19, 0.995, 0.72]
    items = [{"id": key, "visual_id": key, "page": 1, "anchor_index": i, "alt": key,
              "anchor_sha256": sha256(key.encode()).hexdigest(), "binding": {"atom_key": "a", "block_key": "b"}}
             for i, key in enumerate(catalog)]
    figures._group_lecture_figures(items, catalog, evidence)
    assert all("visual_id" not in item and item["box"] == [0.04, 0.19, 0.995, 0.72] for item in items)
    rows = [item | {"origin": "original_region", "asset": {"sha256": "f" * 64, "ext": "png"}} for item in items]
    text = assemble_figure_layout("a\n\nb", rows, delivery_id="test", display_policy=DISPLAY_POLICY)
    frozen = freeze_delivery({}, "notes/test.md", "test", text, rows, display_policy=DISPLAY_POLICY)
    assert [d["figure_ids"] for d in frozen["displays"]] == [["a", "b"]]
    assert text.count("![") == 1
    for row in rows:
        row.pop("paired_panel")
    assert assemble_figure_layout("a\n\nb", rows, delivery_id="test", display_policy=DISPLAY_POLICY).count("![") == 2


@pytest.mark.parametrize("same_block, second_index, described", [(False, 1, True), (True, 3, True), (True, 1, False)])
def test_unrelated_panels_are_not_merged(same_block, second_index, described):
    catalog = {
        "a": {"visual_id": "a", "type": "image", "page": 1, "bbox_candidate": [50, 200, 480, 680]},
        "b": {"visual_id": "b", "type": "image", "page": 1, "bbox_candidate": [520, 210, 985, 710]},
    }
    evidence = [{"page": 1, "source_description": {"panels": [{"visual_id": key} for key in catalog]}}]
    items = [{"id": k, "visual_id": k, "page": 1, "anchor_index": i,
              "binding": {"atom_key": "a", "block_key": "same" if same_block else k}}
             for k, i in zip(catalog, (0, second_index))]
    figures._group_lecture_figures(items, catalog, evidence if described else [])
    assert all("box" not in item and item["visual_id"] == item["id"] for item in items)


def test_slide_preserves_context_for_one_placement_but_not_distinct_paragraphs():
    catalog = {key: {"visual_id": key, "page": 1, "type": "image"} for key in ("a", "b", "c")}
    evidence = [{"page": 1, "payload": {"items": [{"visual_id": key} for key in catalog]}}]
    items = [{"id": key, "page": 1, "visual_id": key, "anchor_sha256": key,
              "binding": {"atom_key": "a", "block_key": "b"}} for key in ("a", "b")]
    figures._group_lecture_figures(items, catalog, evidence)
    assert [row["visual_id"] for row in items] == ["a", "b"]
    items[1]["anchor_sha256"] = items[0]["anchor_sha256"]
    figures._group_lecture_figures(items, catalog, evidence)
    assert [row["id"] for row in items] == ["a", "b"]
    assert all("visual_id" not in row and "box" not in row for row in items)


def test_fragmented_diagram_keeps_labels_even_with_separate_anchors():
    catalog = {k: {"visual_id": k, "page": 1, "type": "image",
                   "bbox_candidate": [100, y, 200, y + 80]}
               for k, y in (("top", 100), ("bottom", 600))}
    items = [{"visual_id": k, "id": k, "page": 1, "anchor_sha256": k} for k in catalog]
    figures._group_lecture_figures(items, catalog, [{"page": 1, "source_locations": list(catalog)}])
    assert [item["id"] for item in items] == ["top", "bottom"]
    assert all("visual_id" not in item and "box" not in item for item in items)


def test_only_neighboring_tables_in_the_diagram_block_share_the_slide():
    catalog = {
        "d": {"type": "image", "page": 1, "bbox_candidate": [200, 200, 800, 600]},
        "left": {"type": "table", "page": 1, "bbox_candidate": [100, 600, 450, 850]},
        "right": {"type": "table", "page": 1, "bbox_candidate": [500, 605, 950, 850]},
        "above": {"type": "table", "page": 1, "bbox_candidate": [20, 20, 960, 100]},
    }
    items = [{"id": k, "visual_id": k, "page": 1,
              "binding": {"atom_key": "a", "block_key": "other" if k == "right" else "diagram"}}
             for k in catalog]
    figures._group_lecture_figures(items, catalog, [])
    assert "visual_id" not in items[1]
    assert items[2]["visual_id"] == "right" and items[3]["visual_id"] == "above"
