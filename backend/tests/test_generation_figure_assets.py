import hashlib
from io import BytesIO
from pathlib import Path

from PIL import Image
import pytest

from noodlekb import generation_figure_assets as figures
from noodlekb.generation_illustrations import attach_illustrations
from noodlekb.generation_portable import portable_markdown
from noodlekb.errors import KnowledgeError


class Snapshots:
    def __init__(self):
        self.saved = {}

    def _save_snapshot(self, data, sha, suffix):
        ref = f"snapshots/{sha}{suffix}"
        self.saved[ref] = data
        return ref

    def _snapshot_bytes(self, item):
        raw = self.saved[item.snapshot_ref]
        assert hashlib.sha256(raw).hexdigest() == item.content_sha256
        assert len(raw) == item.byte_size
        return raw


def images(color):
    out = BytesIO()
    Image.new("RGB", (640, 320), color).save(out, format="PNG")
    return out.getvalue()


def fixture():
    material = {"file_id": "file", "view_id": "fixed", "visuals": [
        {"visual_id": key, "page": 3, "type": "image", "archive_member": f"{key}.png"}
        for key in ("v1", "v2", "missing", "uncited")
    ]}
    atoms = [{"atom_key": "atom", "blocks": [{"block_key": "body",
              "evidence_ids": ["v1", "v2", "missing"]}]}]
    md = """<!-- noodlekb-block:s/atom/body -->
The first diagram.

<!-- noodlekb-figure:single:v1 -->

The second diagram.

<!-- noodlekb-figure:single:v2 -->

A repeated reference.

<!-- noodlekb-figure:single:v1 -->

A missing crop.

<!-- noodlekb-figure:single:missing -->

An unscoped image.

<!-- noodlekb-figure:single:uncited -->

| Actual table |
| --- |

<!-- noodlekb-figure:single:v2 -->

[原文 PDF 第 3 页](noodlekb://example)
"""
    return material, atoms, {"markdown": md, "manifest": {}}


def test_fixed_crops_anchor_and_export_without_fetch_on_replay(monkeypatch):
    material, atoms, original = fixture()
    calls = []
    def crop(service, parser, file_id, view_id, visual_id):
        assert (file_id, view_id) == ("file", "fixed")
        calls.append(visual_id)
        if visual_id == "missing":
            raise KnowledgeError("PDF_IMAGE_UNAVAILABLE", "missing", 404)
        return images("red" if visual_id == "v1" else "blue"), "image/png"
    monkeypatch.setattr(figures, "save_image", crop)
    service = Snapshots()
    progress = {"illustration_assets": figures.freeze_assets(service, None, {}, original, material, atoms)}
    inputs = {"illustration_policy": figures.POLICY}
    result = attach_illustrations(service, inputs, progress, original, material, atoms)
    assert result == attach_illustrations(service, inputs, progress, original, material, atoms)
    assert calls == ["v1", "v2", "missing"]
    assert result["markdown"].count("data:image/png") == 2
    assert "noodlekb-figure" not in result["markdown"]
    assert result["markdown"].index("The first diagram.") < result["markdown"].index("data:image") < result["markdown"].index("The second diagram.")
    assert [e["visual_id"] for e in result["manifest"]["illustrations"]] == ["v1", "v2"]
    assert result["manifest"]["markdown_sha256"] == hashlib.sha256(result["markdown"].encode()).hexdigest()
    md, assets = portable_markdown(result["markdown"])
    assert all(k.endswith(".png") and "assets/" + k in md for k in assets)
    assert set(assets.values()) == {images("red"), images("blue")}


def test_explicit_page_only_deduplicates_independently(monkeypatch):
    from noodlekb import generation_visuals
    material, atoms, original = fixture()
    original["markdown"] = original["markdown"].replace("single:v1", "page:v1").replace("single:v2", "page:v2")
    monkeypatch.setattr(figures, "save_image", lambda *a: (_ for _ in ()).throw(KnowledgeError("PDF_IMAGE_UNAVAILABLE", "missing", 404)))
    monkeypatch.setattr(generation_visuals, "_record_image", lambda *a: images("green"))
    service = Snapshots()
    progress = {"visual_pages": {"3": {"image_ref": "test"}}}
    progress["illustration_assets"] = figures.freeze_assets(service, None, progress, original, material, atoms)
    result = figures.render_anchored(service, progress, original, material, atoms, 8)
    assert len(result["manifest"]["illustrations"]) == 1
    assert result["manifest"]["illustrations"][0]["kind"] == "original_page"
    assert "A missing crop." in result["markdown"]


def test_directive_in_fenced_code_is_literal():
    material, atoms, original = fixture()
    original["markdown"] = "<!-- noodlekb-block:s/atom/body -->\n\n```\n\n<!-- noodlekb-figure:single:v1 -->\n\n```\n"
    assert list(figures._anchors(original["markdown"], material, atoms)) == []



def test_batch_adapter_does_not_redownload_same_manifest():
    class Parser:
        def __init__(self):
            self.calls = []
        def poll(self, batch, job, permit):
            permit()
            self.calls.append("poll")
            return {"state": "done"}
        def download_images(self, url, names, fingerprint, permit):
            permit()
            self.calls.append("result")
            assert set(names) == {"a.png", "b.png", "missing.png"}
            return {"a.png": b"a", "b.png": b"b"}
    parser = Parser()
    adapter = figures._PinnedBatch(parser, ["a","b","missing"])
    adapter.select_members([{"visual_id": x, "archive_member": x + ".png"} for x in ("a","b","missing","unselected")])
    permits = []
    def permit():
        permits.append(True)
    for name, data in [("a.png", b"a"), ("b.png", b"b")]:
        assert adapter.poll("batch", "job", permit)["state"] == "done"
        assert adapter.download_image("url", name, "sha", permit) == data
    with pytest.raises(KnowledgeError, match="裁图未随"):
        adapter.download_image("url", "missing.png", "sha", permit)
    assert parser.calls == ["poll", "result"] and len(permits) >= 5


from test_pdf_ingest import complete, pdf_service
from test_generation_visual_flow import FakeVision, VisualParser
from test_section_generation import SectionModel


@pytest.mark.parametrize("literal", [False, True])
def test_generation_freezes_crops_and_validates_candidate_in_publication(pdf_service, literal):
    from noodlekb.generation import GenerationService
    from noodlekb.notes import NoteService

    class Parser(VisualParser):
        def download(self, url, page_count, permit):
            result = super().download(url, page_count, permit)
            result["provider_manifest"] = {"sha256": "fixed"}
            for visual in result["visuals"]:
                visual["archive_member"] = visual["visual_id"] + ".png"
            return result

        def download_images(self, url, members, fingerprint, permit):
            self._call("crop-batch", permit)
            assert fingerprint == "fixed"
            return {name: images("red" if i == 0 else "blue") for i, name in enumerate(members)}

    class Writer(SectionModel):
        output_language = "zh-CN"
        def draft(self, task, material, before_send):
            result = super().draft(task, material, before_send)
            visuals = {v["visual_id"] for v in material["visuals"]}
            first = result["blocks"][0]
            ids = [k for k in first["evidence_ids"] if k in visuals]
            if ids:
                marker = f"![Crop]({ids[0]})" if literal else f"<!-- noodlekb-figure:single:{ids[0]} -->"
                first["markdown"] += f"\n\n{marker}\n\n这一段接在配图后面。"
            return result

    service, _, _ = pdf_service
    parser = Parser()
    source = complete(service, parser, service.sync_pdf("book.pdf", allow_cloud=True)["job_id"])
    vision = FakeVision()
    generator = GenerationService(service, Writer(), vision_client=vision, allow_vision_cloud=True, pdf_parser=parser)
    submitted = generator.submit_pdf(source["file_id"], "notes/crop.md", "paragraph-crop", allow_visual_cloud=True)
    assert submitted["input"]["illustration_policy"] == figures.POLICY
    done = generator.run(submitted["job_id"])
    assert done["state"] == "COMPLETED", done.get("error_code")
    assert parser.calls.count("crop-batch") == 1
    candidate = done["progress"]["candidate"]
    assert candidate["manifest"]["illustrations"]
    assert all(x["kind"] == "mineru_crop" for x in candidate["manifest"]["illustrations"])
    saved = NoteService(service).read_note(done["result"]["note_id"])["markdown"]
    assert saved.count("data:image/png") >= 1 and "noodlekb-figure" not in saved
    assert saved.index("data:image/png") < saved.index("这一段接在配图后面")


@pytest.mark.parametrize("available, limit, expected", [
    ({"v1", "v2"}, 8, ["v1", "v2"]),
    ({"v1"}, 8, []),
    ({"v1", "v2"}, 1, []),
])
def test_consecutive_panels_deliver_together_or_not_at_all(monkeypatch, available, limit, expected):
    material, atoms, original = fixture()
    original["markdown"] = (
        "<!-- noodlekb-block:s/atom/body -->\nCompare the two diagrams.\n\n"
        "<!-- noodlekb-figure:single:v1 -->\n\n"
        "<!-- noodlekb-figure:single:v2 -->\n\n"
        "Next paragraph.\n"
    )
    calls = []
    def crop(*args):
        vid = args[-1]
        calls.append(vid)
        if vid not in available:
            raise KnowledgeError("PDF_IMAGE_UNAVAILABLE", "missing", 404)
        return images("red" if vid == "v1" else "blue"), "image/png"
    monkeypatch.setattr(figures, "save_image", crop)
    service = Snapshots()
    assets = figures.freeze_assets(service, None, {}, original, material, atoms)
    progress = {"illustration_assets": assets}
    new = figures.render_anchored(service, progress, original, material, atoms, limit)
    assert [item["visual_id"] for item in new["manifest"].get("illustrations", [])] == expected
    assert calls == ["v1", "v2"]
    assert "noodlekb-figure" not in new["markdown"]
    if expected:
        assert "\n\n![\u914d\u56fe]" in new["markdown"]
    assert new == figures.render_anchored(service, progress, original, material, atoms, limit)
    old = figures.render_anchored(service, progress, original, material, atoms, 8,
                                  policy=figures.LEGACY_POLICY)
    assert [item["visual_id"] for item in old["manifest"]["illustrations"]] == ["v1"]


def test_literal_ids_are_scoped_preserve_panel_groups_and_export_portably(monkeypatch):
    material, atoms, original = fixture()
    original["markdown"] = (
        "<!-- noodlekb-block:s/atom/body -->\nPanel pair.\n\n"
        "![first](v1)\n\n"
        "<!-- noodlekb-figure:single:v2 -->\n\n"
        "No external assets.\n\n![remote](https://example.test/external.png)\n\n"
        "No traversal.\n\n![bad](../v1)\n\n"
        "No other evidence.\n\n![uncited](uncited)\n\n"
        "No unknown evidence.\n\n![unknown](no-such-id)\n\n"
        "## New section\n\nOutside a block.\n\n![outside](v1)\n\n"
        "```md\n![literal code](v1)\n```\n"
    )
    calls = []
    def crop(*args):
        vid = args[-1]
        calls.append(vid)
        return images("red" if vid == "v1" else "blue"), "image/png"
    monkeypatch.setattr(figures, "save_image", crop)
    service = Snapshots()
    assets = figures.freeze_assets(service, None, {}, original, material, atoms)
    result = figures.render_anchored(service, {"illustration_assets": assets}, original, material, atoms, 8)
    assert calls == ["v1", "v2"]
    assert [x["visual_id"] for x in result["manifest"]["illustrations"]] == ["v1", "v2"]
    md, portable = portable_markdown(result["markdown"])
    assert "data:image" not in md and len(portable) == 2
    assert "![literal code](v1)" in md
    for rejected in ("![remote]", "![bad]", "![uncited]", "![unknown]", "![outside]"):
        assert rejected not in md

    old = figures.render_anchored(service, {"illustration_assets": assets}, original, material, atoms, 8,
                                  policy=figures.GROUP_POLICY)
    assert "![first](v1)" in old["markdown"]
    assert [x["visual_id"] for x in old["manifest"]["illustrations"]] == ["v2"]
