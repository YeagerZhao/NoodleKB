"""Only fixed, unique same-page evidence may supplement an OCR relation."""
from contextlib import nullcontext
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from noodlekb import generation_material as gm
from noodlekb.generation_workflow_v4 import review_excerpts


def source(monkeypatch, *pages):
    revision = SimpleNamespace(file_id="doc", content_sha256="sha")
    session = MagicMock()
    session.get.return_value = revision
    monkeypatch.setattr(gm, "Session", lambda _: nullcontext(session))
    sheets = [MagicMock() for _ in pages]
    for sheet, text in zip(sheets, pages):
        sheet.get_textpage.return_value.get_text_bounded.return_value = text
    monkeypatch.setattr(gm, "open_pdf_document", lambda data: nullcontext(sheets))
    service = MagicMock()
    material = {"file_id": "doc", "revision_id": "rev", "content_sha256": "sha",
                "material_hash": "fixed", "units": [
                    {"page": 1, "kind": "table", "unit_id": "a", "text": "(α  0.2) legend"},
                    {"page": 2, "kind": "text", "unit_id": "b", "text": "other text"}]}
    return service, material


def test_relation_visible_in_writing_and_review_without_replacing_ocr(monkeypatch):
    service, material = source(monkeypatch, "footnote (α ≥ 0.2) PRIVATE", "α ≤ 0.2")
    original = deepcopy(material)
    projected = gm.with_native_text_hints(service, material)
    assert material == original and projected["material_hash"] == original["material_hash"]
    first, second = projected["units"]
    assert first["text"] == "(α  0.2) legend"
    evidence = gm.writing_unit(first, projected)["text"]
    assert evidence.startswith(first["text"]) and "α ≥ 0.2" in evidence and "PRIVATE" not in evidence
    assert gm.writing_unit(second, projected) == second
    bodies = [{"atom_key": "topic", "blocks": [{"block_key": "part", "evidence_ids": ["a"]}]}]
    assert review_excerpts(bodies, projected)[0]["text"] == evidence


@pytest.mark.parametrize("native", ["", "α ≥ 0.20", "β ≥ 0.2", "α ≥ 0.2 or α < 0.2",
                                    "α > 0.2 and α > 0.2", "α\n≤ 0.2", "α  0.2"])
def test_skip_absent_or_ambiguous_native_match_even_when_next_page_matches(monkeypatch, native):
    service, material = source(monkeypatch, native, "α ≥ 0.2")
    assert gm.with_native_text_hints(service, material) == material


def test_do_not_read_pixels_when_ocr_target_is_ambiguous_or_already_complete(monkeypatch):
    service, material = source(monkeypatch, "α ≥ 0.2")
    material["units"][1].update(page=1, text="α ≤ 0.2")
    assert gm.with_native_text_hints(service, material) == material
    service._snapshot_bytes.assert_not_called()


def test_no_hint_from_other_revision_contents_or_invalid_pdf(monkeypatch):
    service, material = source(monkeypatch, "α ≥ 0.2")
    other = material | {"content_sha256": "changed"}
    assert gm.with_native_text_hints(service, other) == other
    service._snapshot_bytes.assert_not_called()
    monkeypatch.setattr(gm, "open_pdf_document", MagicMock(side_effect=ValueError("no text layer")))
    assert gm.with_native_text_hints(service, material) == material
