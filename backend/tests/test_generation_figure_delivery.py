"""Phase C shared figure pipeline, no remote provider or formal library."""
from hashlib import sha256
from io import BytesIO

import pytest
from PIL import Image

from noodlekb.errors import KnowledgeError
from noodlekb.generation_figure_delivery import (
    adopt_figure_review, clean_image_markup, crop_original, delivery_states,
    finish_delivery, image_identity, prepare_delivery, relative_image, stage_managed_assets,
    verify_managed_delivery,
)
from noodlekb.note_files import normalize_note_path
from noodlekb.service import FileService
from test_pdf_ingest import FIXTURES


def png(color):
    out = BytesIO()
    Image.new("RGB", (21, 16), color).save(out, "PNG")
    return out.getvalue()


def hash_text(s):
    return sha256(s.encode("utf-8")).hexdigest()


@pytest.mark.parametrize("lane", ["internal", "mcp"])
@pytest.mark.parametrize("origin", ["mineru_crop", "original_region", "original_page"])
def test_cold_prepare_review_freeze_and_local_verify(lane, origin, tmp_path, database):
    root, cache = tmp_path/"library", tmp_path/"data"
    root.mkdir()
    (cache/'snapshots').mkdir(parents=True)
    service = FileService(database, root, cache)
    fixture = FIXTURES / "source" / "reading-guide.pdf"
    pdf = fixture.read_bytes()
    source = {"revision_id": "fixture", "pdf_sha256": sha256(pdf).hexdigest()}
    paragraph = "Inspect both panels of the figure."
    item = {"id": "figure:1", "page": 1, "required": True, "visual_id": "p1-v1",
            "anchor_sha256": hash_text(paragraph), "alt": "Figure 1"}
    if origin == "original_region":
        item["box"] = [0.2, 0.2, 0.72, 0.72]
    lookups = []
    def supplier(row):
        lookups.append(row["visual_id"])
        return png("white") if origin == "mineru_crop" else None

    prepared = prepare_delivery(service, pdf, source, f"notes/{lane}.md", lane,
                                "# Note\n\n"+paragraph+"\n\n![stray]", [item], mineru_crop=supplier)
    assets = prepared["prepared"]
    assert lookups == ["p1-v1"]
    assert assets["figures"][0]["origin"] == origin
    assert not (root/"notes").exists()
    reviewed = {"prepared_sha256": assets["prepared_sha256"], "review_sha256": prepared["review_sha256"],
                "verdicts": [{"id": "figure:1", "accepted": True}]}
    with pytest.raises(KnowledgeError, match="审阅"):
        finish_delivery(prepared | {"target":"notes/another.md"}, reviewed)
    result = finish_delivery(prepared, reviewed)
    assert result["save_state"] == "ready"
    text, final = result["markdown"], result["delivery"]
    assert "stray" not in text and paragraph+"\n\n![Figure 1]" in text
    with pytest.raises(KnowledgeError) as absent:
        verify_managed_delivery(service, final, text)
    assert absent.value.code == "FIGURE_ASSET_MISSING"
    stage_managed_assets(service, final)
    stage_managed_assets(service, final)
    verify_managed_delivery(service, final, text)
    published = root/f"notes/{lane}.md"
    published.write_text(text, encoding="utf-8")
    asset = published.parent/relative_image(final["figures"][0]["asset"], delivery_id=lane)
    assert image_identity(asset.read_bytes())["sha256"] in text
    asset.write_bytes(png("black"))
    with pytest.raises(KnowledgeError) as changed:
        verify_managed_delivery(service, final, text)
    assert changed.value.code == "FIGURE_ASSET_CHANGED"
    assert delivery_states(text_ready=True, issues=[], frozen=final)["save_state"] == "ready"


def test_figure_review_gate_and_one_repair():
    source={"revision_id": "r"}
    one={"id": "a", "page": 1, "required": True, "asset": {"sha256": "a"*64}}
    from noodlekb.generation_contracts import canonical_hash
    prepared={"source": source, "figures": [one]}
    prepared["prepared_sha256"]=canonical_hash(prepared)
    review={"prepared_sha256": prepared["prepared_sha256"],
            "verdicts":[{"id": "a", "accepted": False, "reason": "missing_panel"}]}
    result=adopt_figure_review(prepared, review)
    assert not result["ready"]
    assert delivery_states(text_ready=True, issues=result["unresolved"])["save_state"] == "blocked"
    called=[]
    def repair(item, verdict):
        called.append(item["id"])
        return item | {"asset":{"sha256":"b"*64}}
    assert adopt_figure_review(prepared, review, repair=repair)["ready"]
    assert called == ["a"]
    with pytest.raises(KnowledgeError):
        adopt_figure_review(prepared, {"prepared_sha256": "stale"})
    with pytest.raises(KnowledgeError):
        adopt_figure_review(prepared, review, repair=lambda a,b:a|{"page":2})


def test_asset_directory_is_reserved_and_bare_image_rule_respects_fences(tmp_path, database):
    root=tmp_path/"library"
    root.mkdir()
    service=FileService(database, root, tmp_path/"data")
    with pytest.raises(KnowledgeError):
        normalize_note_path(service,"notes/.noodle-assets/a.md")
    code="\x60\x60\x60md\n![example]\n\x60\x60\x60"
    assert clean_image_markup("![broken]\n"+code) == code


def test_visible_crop_uses_rotation_and_nondefault_cropbox():
    # A nonzero CropBox trims the solid red area outside it; /Rotate rotates
    # the visible page. Crop [0,..,.5,..] selects the displayed left half.
    command = b"1 0 0 rg 0 0 200 200 re f 1 1 1 rg 25 35 120 80 re f 0 0 1 rg 25 35 120 40 re f"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /CropBox [25 35 145 115]"
        b" /Rotate 90 /Contents 4 0 R /Resources <<>> >>",
        b"<< /Length "+str(len(command)).encode()+b" >>\nstream\n"+command+b"\nendstream",
    ]
    raw = bytearray(b"%PDF-1.7\n")
    xrefs = []
    for i, body in enumerate(objects,1):
        xrefs.append(len(raw))
        raw.extend(f"{i} 0 obj\n".encode()+body+b"\nendobj\n")
    xref = len(raw)
    raw.extend(b"xref\n0 5\n0000000000 65535 f \n")
    raw.extend(b"".join(f"{ofs:010d} 00000 n \n".encode() for ofs in xrefs))
    raw.extend(f"trailer\n<< /Root 1 0 R /Size 5 >>\nstartxref\n{xref}\n%%EOF".encode())
    full = crop_original(bytes(raw),1,scale=1)
    half = crop_original(bytes(raw),1,[0.,0.,.5,1.],scale=1)
    assert (image_identity(full)["width"],image_identity(full)["height"]) == (80,120)
    with Image.open(BytesIO(full)) as image, Image.open(BytesIO(half)) as crop:
        assert crop.size == (40,120)
        assert crop.getpixel((20,60)) == image.getpixel((20,60)) == (0,0,255)
        assert image.getpixel((60,60)) == (255,255,255)


def test_two_objects_one_full_page_display_survives_freeze_and_verification(tmp_path, database):
    from noodlekb.generation_figure_delivery import DISPLAY_POLICY, freeze_delivery
    root, cache = tmp_path/"library", tmp_path/"data"
    root.mkdir()
    (cache/"snapshots").mkdir(parents=True)
    service = FileService(database, root, cache)
    raw = (FIXTURES/"source"/"reading-guide.pdf").read_bytes()
    source = {"revision_id":"fixture", "pdf_sha256":sha256(raw).hexdigest()}
    text = "# Note\n\nFirst diagram.\n\nSecond diagram."
    items = [
        {"id":"fig-a", "page":1, "required":True, "anchor_sha256":hash_text("First diagram."), "alt":"First"},
        {"id":"fig-b", "page":1, "required":True, "anchor_sha256":hash_text("Second diagram."), "alt":"Second"},
    ]
    prepared = prepare_delivery(service, raw, source, "notes/test.md", "delivery", text,
                                items, display_policy=DISPLAY_POLICY)
    approved = {"review_sha256":prepared["review_sha256"],
                "prepared_sha256":prepared["prepared"]["prepared_sha256"],
                "verdicts":[{"id":x["id"], "accepted":True} for x in items]}
    result = finish_delivery(prepared, approved)
    frozen = result["delivery"]
    assert len(frozen["figures"]) == 2
    assert [x["figure_ids"] for x in frozen["displays"]] == [["fig-a", "fig-b"]]
    assert result["markdown"].count("![") == 1
    assert "Second diagram.\n\n[" in result["markdown"]
    stage_managed_assets(service, frozen)
    verify_managed_delivery(service, frozen, result["markdown"])
    with pytest.raises(KnowledgeError):
        freeze_delivery(source, "notes/test.md", "delivery", result["markdown"], frozen["figures"])
