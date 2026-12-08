"""Unknown visual inventories remain readable, never count as reviewed-empty."""
import hashlib
import json
from types import SimpleNamespace

import pytest

from noodlekb.errors import KnowledgeError
from noodlekb.generation_material import material_from_read
from noodlekb.parsing.ingest import read_pdf


def source_artifact(visuals="absent"):
    value = {"page_count": 2, "headings": [], "blocks": [
        {"block_id": "p1-b1", "page": 1, "type": "text", "text": "First physical page."},
        {"block_id": "p2-b2", "page": 2, "type": "text", "text": "Second physical page."}]}
    if visuals != "absent":
        value["visuals"] = visuals
    return value


def read_stored(tmp_path, artifact, page=None):
    raw = json.dumps(artifact, ensure_ascii=False).encode("utf-8")
    path = tmp_path / "fixed.pdf-view.json"
    path.write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    service = SimpleNamespace(data_root=tmp_path)
    source = SimpleNamespace(file_id="f")
    revision = SimpleNamespace(revision_id="r", content_sha256="a" * 64)
    view = SimpleNamespace(view_id="v", revision_id="r", internal_output_ref=path.name, output_sha256=digest)
    job = SimpleNamespace(view_id="v", revision_id="r", page_count=2)
    session = SimpleNamespace(scalar=lambda _: job)
    result = read_pdf(service, session, source, revision, view, page)
    assert path.read_bytes() == raw  # Backward-compatible projection never rewrites the old snapshot.
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
    return result


def generation_material(read):
    return material_from_read(read, title="Fixed lecture", relative_path="lecture.pdf")


def test_legacy_missing_inventory_still_reads_but_generation_is_blocked(tmp_path):
    read = read_stored(tmp_path, source_artifact())
    assert read["blocks"] and read["visuals"] == []
    assert read["visual_inventory_known"] is False
    with pytest.raises(KnowledgeError) as error:
        generation_material(read)
    assert error.value.code == "GENERATION_VISUAL_INVENTORY_UNKNOWN"


def test_explicit_empty_inventory_is_known_and_can_generate(tmp_path):
    read = read_stored(tmp_path, source_artifact([]))
    assert read["visual_inventory_known"] is True
    assert len(generation_material(read)["units"]) == 2


def test_known_nonempty_inventory_still_requires_visual_evidence(tmp_path):
    read = read_stored(tmp_path, source_artifact([
        {"visual_id": "p2-v1", "page": 2, "type": "chart", "caption": ""}]))
    assert read["visual_inventory_known"] is True
    with pytest.raises(KnowledgeError) as error:
        generation_material(read)
    assert error.value.code == "GENERATION_VISUAL_EVIDENCE_REQUIRED"


@pytest.mark.parametrize("artifact,known", [(source_artifact(), False), (source_artifact([]), True),
    (source_artifact([{"visual_id": "p2-v1", "page": 2, "type": "image", "caption": ""}]), True)])
def test_page_filter_preserves_full_view_inventory_status(tmp_path, artifact, known):
    read = read_stored(tmp_path, artifact, page=1)
    assert read["page"] == 1 and len(read["blocks"]) == 1 and read["visuals"] == []
    assert read["visual_inventory_known"] is known


def test_untagged_read_does_not_claim_its_empty_list_was_checked(tmp_path):
    read = read_stored(tmp_path, source_artifact([]))
    read.pop("visual_inventory_known", None)
    with pytest.raises(KnowledgeError) as error:
        generation_material(read)
    assert error.value.code == "GENERATION_VISUAL_INVENTORY_UNKNOWN"
