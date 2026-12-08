"""Source-order output remains identical through JSONB and a service restart."""
from copy import deepcopy

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from noodlekb.generation import GenerationService
from noodlekb.generation_contracts import canonical_hash
from noodlekb.generation_material import read_pdf_material
from noodlekb.generation_models import AtomResult, GenerationJob
from noodlekb.generation_render import render_note
from noodlekb.notes import NoteService
from test_note_generation import FakeGenerationModel, ProcessInterrupted
from test_pdf_ingest import FakeParser, complete, pdf_service


class StructuralParser(FakeParser):
    def download(self, url, page_count, policy):
        artifact = super().download(url, page_count, policy)
        artifact["blocks"].insert(0, {"block_id": "h2", "page": 1, "type": "header", "text": "First header"})
        artifact["blocks"].append({"block_id": "h1", "page": page_count, "type": "header", "text": "Last header"})
        return artifact


class StructuralModel(FakeGenerationModel):
    def plan(self, material, before_send):
        teaching = material | {"units": [u for u in material["units"] if u["kind"] != "header"]}
        plan = super().plan(teaching, before_send)
        # Keep the actual source order in the initial model response; JSONB will
        # legally reorder these object keys. Neither order may change the note.
        plan["omissions"] = {"h2": "First structural header", "h1": "Last structural header"}
        self.original_plan = deepcopy(plan)
        return plan


def test_jsonb_and_restart_preserve_same_job_markdown_manifest_and_hash(pdf_service, monkeypatch):
    service, _, _ = pdf_service
    source = complete(service, StructuralParser(), service.sync_pdf("book.pdf", allow_cloud=True)["job_id"])
    model = StructuralModel()
    generator = GenerationService(service, model)
    job_id = generator.submit_pdf(source["file_id"], "notes/stable.md", "stable-order")["job_id"]
    monkeypatch.setattr(generator, "_after_atom", lambda *_: (_ for _ in ()).throw(ProcessInterrupted()))
    with pytest.raises(ProcessInterrupted):
        generator.run(job_id)
    service.stop()
    service.start()
    restarted = GenerationService(service, model)
    restarted.resume(job_id)
    done = restarted.run(job_id)
    assert done["state"] == "COMPLETED", done
    with Session(service.engine) as session:
        persisted = deepcopy(session.get(GenerationJob, job_id).progress)
        records = {row.atom_key: row for row in session.scalars(select(AtomResult).where(AtomResult.job_id == job_id))}
        atoms = [deepcopy(records[item["atom_key"]].body) | {
            "result_id": records[item["atom_key"]].result_id,
            "result_sha256": records[item["atom_key"]].content_sha256,
        } for item in model.original_plan["atoms"]]
    material = read_pdf_material(service, source["file_id"])
    direct = render_note(model.original_plan, atoms, material)
    roundtripped = render_note(persisted["plan"], atoms, material)
    saved = NoteService(service).read_note(done["result"]["note_id"])
    assert direct == roundtripped
    assert direct["markdown"] == saved["markdown"]
    assert direct["manifest"] == persisted["candidate"]["manifest"] == saved["assembly_manifest"]
    assert direct["manifest"]["markdown_sha256"] == saved["content_sha256"]
    assert direct["markdown"].index("`h2`") < direct["markdown"].index("`h1`")
    assert canonical_hash(direct) == canonical_hash(roundtripped)
    assert model.calls == [("plan", None), ("draft", "a0"), ("draft", "a1"), ("review", None)]
