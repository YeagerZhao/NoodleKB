"""Isolated PostgreSQL flow over a real fixture PDF and controlled model adapters."""

import hashlib
import re
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient

from noodlekb.errors import KnowledgeError
from noodlekb.generation import GenerationService
from noodlekb.generation_models import GenerationJob
from noodlekb.note_models import NoteOperation, NoteRevision
from noodlekb.note_operations import now
from noodlekb.notes import NoteService
from noodlekb.parsing.pdf import normalize_blocks
from noodlekb.source_refs import parse_source_ref
from test_generation_api import request_for
from test_note_generation import ProcessInterrupted, count
from test_pdf_ingest import FIXTURES, FakeParser, complete, pdf_service
from test_read_access import OWNER, app_for
from test_section_generation import SectionModel


class VisualParser(FakeParser):
    visual_pages = 2

    def download(self, url, page_count, policy):
        self._call("download", policy)
        rows = []
        for index in range(page_count):
            page = index + 1
            rows.extend([
                {"type": "text", "text_level": 1, "text": f"Section {page}", "page_idx": index},
                {"type": "text", "text": f"Source text on page {page}", "page_idx": index},
            ])
            if page <= self.visual_pages:
                rows.append({"type": "image", "image_caption": f"Figure on physical page {page}", "page_idx": index})
        return normalize_blocks(rows, page_count)


class FakeVision:
    def __init__(self, profile="visual-v1", fail_page=None):
        self.profile_hash = hashlib.sha256(profile.encode()).hexdigest()
        self.fail_page = fail_page
        self.calls = []
        self.last_call = None

    def describe(self, page, visuals, page_text, image, *, before_send):
        assert before_send() is not False
        assert page_text and image.startswith(b"\x89PNG\r\n\x1a\n")
        assert len(visuals) == 1 and visuals[0]["page"] == page
        self.calls.append(page)
        self.last_call = {"operation": "vision", "usage": {"total_tokens": 10}}
        failed = self.fail_page == page
        return {"page": page, "items": [{
            "visual_id": visuals[0]["visual_id"],
            "status": "failed" if failed else "interpreted",
            "description": "" if failed else f"Controlled interpretation of physical page {page}.",
            "reason": "Controlled obscured legend." if failed else "",
        }]}


def interrupt(*args, **kwargs):
    raise ProcessInterrupted()


def submit(generator, source, *, task_grant=True):
    return generator.submit_pdf(source["file_id"], "notes/visual.md", "visual-job", allow_visual_cloud=task_grant)


def restart(service, text, vision, *, cloud=True):
    service.stop()
    service.start()
    return GenerationService(service, text, vision_client=vision, allow_vision_cloud=cloud)


def assert_fixed_visual_references(service, source, saved):
    refs = {ref for ref in re.findall(r"\]\((noodlekb://[^)]+)\)", saved["markdown"])}
    read_pages = set()
    for ref in refs:
        location = parse_source_ref(ref)
        assert all(location[key] == source[key] for key in ("file_id", "revision_id", "view_id"))
        page = service.read_revision(location.pop("file_id"), **location)
        read_pages.add(page["page"])
        expected = [page["page"]] if page["page"] <= 2 else []
        assert [visual["page"] for visual in page["visuals"]] == expected
    assert read_pages == set(range(1, source["page_count"] + 1))


@pytest.fixture
def visual_generation(pdf_service):
    service, _, _ = pdf_service
    source = complete(service, VisualParser(), service.sync_pdf("book.pdf", allow_cloud=True)["job_id"])
    text, vision = SectionModel(), FakeVision()
    generator = GenerationService(service, text, vision_client=vision, allow_vision_cloud=True)
    return service, source, text, vision, generator


def test_sparse_layout_uses_pixels_once_without_losing_original_or_resending_real_tables(visual_generation):
    from noodlekb.generation_diagnostics import CLOSEOUT_DELIVERY_POLICY
    from noodlekb.generation_material import writing_unit
    from noodlekb.generation_visuals import prepare_visual_material

    _, source, _, vision, generator = visual_generation
    job_id = submit(generator, source)["job_id"]
    job = generator.jobs.change(job_id, state="RUNNING", progress={"attempt_id": "grid"})
    job["input"].update(delivery_policy=CLOSEOUT_DELIVERY_POLICY, preserve_planned_blocks=True)
    base = generator._material(job)
    html = '<table><tr><td colspan="8">Root A</td>' + '<td></td>' * 180 + '</tr></table>'
    grid = {"unit_id": "grid", "kind": "table", "page": 1, "text": html}
    ordinary = dict(grid, page=2, unit_id="real", text="<table><tr><td>B</td></tr></table>")
    base["units"].extend([grid, ordinary])
    for vis in base["visuals"]:
        vis["type"] = "table"
    result = prepare_visual_material(generator, job, "grid", base)
    job["progress"] = generator.jobs.get(job_id)["progress"]
    replay = prepare_visual_material(generator, job, "grid", base)
    assert vision.calls == [1] and result == replay
    assert grid["text"] == html and writing_unit(grid, base | {"preserve_planned_blocks": True}) == grid
    projected = writing_unit(grid, result | {"preserve_planned_blocks": True})
    assert "Root A" in projected["text"] and "<td>" not in projected["text"]
    assert writing_unit(ordinary, result) == ordinary


def test_page_checkpoint_survives_restart_and_publishes_fixed_source(visual_generation, monkeypatch):
    service, source, text, vision, generator = visual_generation
    job = submit(generator, source)
    job_id = job["job_id"]
    base_hash = job["input"]["material_hash"]
    monkeypatch.setattr(generator, "_after_visual", interrupt)
    with pytest.raises(ProcessInterrupted):
        generator.run(job_id)
    first = generator.get_job(job_id)["progress"]
    assert set(first["visual_pages"]) == {"1"}
    assert first.get("plan") is None and vision.calls == [1] and text.calls == []

    text_after_page, vision_after_page = SectionModel(), FakeVision()
    restarted = restart(service, text_after_page, vision_after_page)
    restarted.resume(job_id)
    monkeypatch.setattr(restarted, "_after_atom", interrupt)
    with pytest.raises(ProcessInterrupted):
        restarted.run(job_id)
    halfway = restarted.get_job(job_id)["progress"]
    assert set(halfway["visual_pages"]) == {"1", "2"}
    assert halfway["visual_pages"]["1"] == first["visual_pages"]["1"]
    assert halfway["effective_material_hash"] != base_hash
    assert vision_after_page.calls == [2]
    assert text_after_page.calls == [("plan", None), ("draft", "a0")]

    final_text, final_vision = SectionModel(), FakeVision()
    restarted = restart(service, final_text, final_vision)
    restarted.resume(job_id)
    done = restarted.run(job_id)
    assert done["state"] == "COMPLETED", done
    assert done["input"]["material_hash"] == base_hash
    assert done["progress"]["effective_material_hash"] == halfway["effective_material_hash"]
    assert done["progress"]["plan"] == halfway["plan"]
    assert final_vision.calls == [] and final_text.calls == [("draft", "a1"), ("review", None)]
    assert count(service.engine, NoteRevision) == 1
    saved = NoteService(service).read_note(done["result"]["note_id"])
    assert saved["assembly_manifest"]["source"]["material_hash"] == halfway["effective_material_hash"]
    assert all(f"Controlled interpretation of physical page {page}." in saved["markdown"] for page in (1, 2))
    assert_fixed_visual_references(service, source, saved)


def test_failed_page_is_retried_without_recomputing_completed_page(visual_generation):
    service, source, text, vision, generator = visual_generation
    vision.fail_page = 2
    job_id = submit(generator, source)["job_id"]
    failed = generator.run(job_id)
    assert failed["state"] == "FAILED", failed
    assert set(failed["progress"]["visual_pages"]) == {"1"}
    assert "2" in failed["progress"]["visual_failures"]
    assert vision.calls == [1, 2] and text.calls == [] and count(service.engine, NoteRevision) == 0

    vision.fail_page = None
    generator.resume(job_id)
    done = generator.run(job_id)
    assert done["state"] == "COMPLETED", done
    assert done["progress"]["visual_pages"]["1"] == failed["progress"]["visual_pages"]["1"]
    assert set(done["progress"]["visual_pages"]) == {"1", "2"}
    assert vision.calls == [1, 2, 2]
    assert count(service.engine, NoteRevision) == 1


@pytest.mark.parametrize("task_grant,cloud", [(False, True), (True, False)])
def test_visual_cloud_requires_task_and_runtime_permission(visual_generation, task_grant, cloud):
    service, source, text, vision, _ = visual_generation
    generator = GenerationService(service, text, vision_client=vision, allow_vision_cloud=cloud)
    with pytest.raises(KnowledgeError) as denied:
        submit(generator, source, task_grant=task_grant)
    assert denied.value.status in {403, 503}
    assert "VISUAL" in denied.value.code or "VISION" in denied.value.code
    assert vision.calls == [] and text.calls == []
    assert count(service.engine, GenerationJob) == 0


@pytest.mark.parametrize("change", ["revoked", "profile"])
def test_runtime_change_blocks_unfinished_visual_job(visual_generation, monkeypatch, change):
    service, source, text, vision, generator = visual_generation
    job_id = submit(generator, source)["job_id"]
    monkeypatch.setattr(generator, "_after_visual", interrupt)
    with pytest.raises(ProcessInterrupted):
        generator.run(job_id)
    replacement = FakeVision(profile="visual-v2" if change == "profile" else "visual-v1")
    restarted = restart(service, text, replacement, cloud=change != "revoked")
    with pytest.raises(KnowledgeError) as rejected:
        restarted.resume(job_id)
    assert rejected.value.status in ({409} if change == "profile" else {403, 503})
    assert restarted.get_job(job_id)["progress"]["visual_pages"].keys() == {"1"}
    assert replacement.calls == [] and text.calls == []
    assert count(service.engine, NoteRevision) == 0


@pytest.mark.parametrize("change", [
    "payload", "swapped_pages", "corrupted_image", "missing_image", "missing_checkpoint", "effective_hash",
])
def test_g3a_recovery_rechecks_visual_results_and_snapshot_bytes(visual_generation, monkeypatch, change):
    service, source, text, vision, generator = visual_generation
    job = submit(generator, source)
    with monkeypatch.context() as patch:
        patch.setattr(generator.notes.operations, "_finalize_locked", interrupt)
        with pytest.raises(ProcessInterrupted):
            generator.run(job["job_id"])
    operation = generator.notes.find_operation(job["progress"]["publication_key"])
    assert operation["state"] == "FILE_APPLIED"
    progress = generator.get_job(job["job_id"])["progress"]
    if change in {"payload", "swapped_pages", "missing_checkpoint", "effective_hash"}:
        with service.job_transaction() as session:
            row = session.get(GenerationJob, job["job_id"])
            modified = deepcopy(row.progress)
            records = modified["visual_pages"]
            if change == "payload":
                records["1"]["payload"]["items"][0]["description"] = "Unbound substituted interpretation."
            elif change == "swapped_pages":
                records["1"], records["2"] = records["2"], records["1"]
            elif change == "missing_checkpoint":
                del records["1"]
            else:
                modified["effective_material_hash"] = "0" * 64
            row.progress, row.updated_at = modified, now()
    else:
        image_path = (service.data_root / progress["visual_pages"]["1"]["image_ref"]).resolve()
        assert image_path.is_relative_to(service.data_root) and image_path.is_file()
        if change == "corrupted_image":
            image_path.write_bytes(b"substituted image bytes")
        else:
            image_path.unlink()
    text_calls, vision_calls = list(text.calls), list(vision.calls)
    with pytest.raises(KnowledgeError) as rejected:
        generator.notes.recover_operation(operation["operation_id"])
    assert rejected.value.code.startswith(("GENERATION_", "SNAPSHOT_"))
    if change in {"missing_checkpoint", "effective_hash"}:
        failed = generator.run(job["job_id"])
        assert failed["state"] == "FAILED" and failed["error_code"] == rejected.value.code, failed
    assert count(service.engine, NoteRevision) == 0
    assert text.calls == text_calls and vision.calls == vision_calls


def test_completed_g3a_receipt_survives_job_interrupt_and_revocation(visual_generation, monkeypatch):
    service, source, text, vision, generator = visual_generation
    job = submit(generator, source)
    monkeypatch.setattr(generator, "_record_published", interrupt)
    with pytest.raises(ProcessInterrupted):
        generator.run(job["job_id"])
    operation = generator.notes.find_operation(job["progress"]["publication_key"])
    assert operation["state"] == "COMPLETED"
    assert count(service.engine, NoteRevision) == count(service.engine, NoteOperation) == 1

    fresh_text, fresh_vision = SectionModel(), FakeVision(profile="visual-v2")
    restarted = restart(service, fresh_text, fresh_vision, cloud=False)
    recovered = restarted.resume(job["job_id"])
    assert recovered["state"] == "COMPLETED" and recovered["result"] == operation["result"]
    assert restarted.run(job["job_id"])["result"] == operation["result"]
    assert fresh_text.calls == [] and fresh_vision.calls == []
    assert count(service.engine, NoteRevision) == count(service.engine, NoteOperation) == 1


def test_nonvisual_job_has_no_visual_profile_and_resumes_after_visual_changes(pdf_service, monkeypatch):
    service, _, _ = pdf_service
    source = complete(service, FakeParser(), service.sync_pdf("book.pdf", allow_cloud=True)["job_id"])
    initial_vision, text = FakeVision(), SectionModel()
    generator = GenerationService(service, text, vision_client=initial_vision, allow_vision_cloud=True)
    job = submit(generator, source)
    assert "visual_profile_hash" not in job["input"]
    monkeypatch.setattr(generator, "_after_atom", interrupt)
    with pytest.raises(ProcessInterrupted):
        generator.run(job["job_id"])
    frozen = generator.get_job(job["job_id"])["progress"]["plan"]

    fresh_vision = FakeVision(profile="visual-v2")
    restarted = restart(service, text, fresh_vision, cloud=False)
    restarted.resume(job["job_id"])
    done = restarted.run(job["job_id"])
    assert done["state"] == "COMPLETED", done
    assert done["progress"]["plan"] == frozen
    assert "visual_pages" not in done["progress"]
    assert initial_vision.calls == fresh_vision.calls == []
    assert count(service.engine, NoteRevision) == 1


def test_owner_http_requires_explicit_boolean_visual_permission(database, roots):
    with TestClient(app_for(database, roots)) as client:
        (roots[0] / "lecture.pdf").write_bytes((FIXTURES / "source/reading-guide.pdf").read_bytes())
        service = client.app.state.service
        source = complete(service, VisualParser(), service.sync_pdf("lecture.pdf", allow_cloud=True)["job_id"])
        vision = FakeVision()
        generator = GenerationService(service, SectionModel(), vision_client=vision, allow_vision_cloud=True)
        client.app.state.generation = generator
        body = request_for(source)
        route = "/v1/note-generation"
        refused = client.post(route, headers=OWNER, json=body)
        assert refused.status_code == 403 and refused.json()["code"] == "GENERATION_VISUAL_CLOUD_NOT_ALLOWED"
        invalid = client.post(route, headers=OWNER, json=body | {"allow_visual_cloud": "true"})
        assert invalid.status_code == 422 and invalid.json()["code"] == "INVALID_REQUEST"
        assert vision.calls == []
        queued = client.post(route, headers=OWNER, json=body | {"allow_visual_cloud": True})
        assert queued.status_code == 202, queued.text
        done = generator.run(queued.json()["job_id"])
        assert done["state"] == "COMPLETED" and vision.calls == [1, 2], done


@pytest.mark.parametrize("failure", [None, "provider", "render"])
def test_visual_slots_refill_without_waiting_for_slow_page(pdf_service, monkeypatch, failure):
    from threading import Event, get_ident
    from noodlekb import generation_visuals

    service, _, _ = pdf_service
    parser = VisualParser()
    parser.visual_pages = 4
    source = complete(service, parser, service.sync_pdf("book.pdf", allow_cloud=True)["job_id"])
    rendered, coordinator = [], get_ident()
    slow, release = Event(), Event()
    render = generation_visuals.render_page_png

    def track_render(data, page):
        assert get_ident() == coordinator
        rendered.append(page)
        if failure == "render" and page == 3:
            release.set()
            raise KnowledgeError("TEST_RENDER_ERROR", "failed page", 422)
        return render(data, page)

    monkeypatch.setattr(generation_visuals, "render_page_png", track_render)

    class Vision(FakeVision):
        parallel_safe = True

        def describe(self, page, *args, **kwargs):
            payload = super().describe(page, *args, **kwargs)
            if page == 1:
                slow.set()
                assert release.wait(10)
            elif page == 2:
                assert slow.wait(10)
                assert rendered == [1, 2]
                if failure == "provider":
                    raise KnowledgeError("TEST_FORBIDDEN", "denied", 403)
            elif page == 3:
                release.set()
            return payload

    vision = Vision()
    gen = GenerationService(service, SectionModel(), vision_client=vision, allow_vision_cloud=True,
                            vision_concurrency=2)
    job_id = submit(gen, source)["job_id"]
    if failure == "provider":
        change = gen.jobs.change

        def checkpoint(*args, **kwargs):
            saved = change(*args, **kwargs)
            if "2" in saved["progress"].get("visual_failures", {}):
                release.set()
            return saved

        monkeypatch.setattr(gen.jobs, "change", checkpoint)
    result = gen.run(job_id)
    if failure:
        assert result["state"] == "FAILED"
        assert result["error_code"] == ("TEST_RENDER_ERROR" if failure == "render" else "TEST_FORBIDDEN")
        assert sorted(vision.calls) == [1, 2]
        assert set(result["progress"]["visual_pages"]) == ({"1", "2"} if failure == "render" else {"1"})
    else:
        assert result["state"] == "COMPLETED"
        assert sorted(vision.calls) == rendered == [1, 2, 3, 4]
        assert set(result["progress"]["visual_pages"]) == {"1", "2", "3", "4"}


def test_parallel_visual_keeps_success_on_other_page_and_resumes_only_failed_page(visual_generation):
    from threading import Barrier
    service, source, text, _, _ = visual_generation

    class ConcurrentVision(FakeVision):
        parallel_safe = True
        gate = Barrier(2)

        def describe(self, page, visuals, page_text, image, *, before_send):
            if self.gate is not None:
                self.gate.wait(timeout=10)  # requires overlapping provider work
            payload = super().describe(page, visuals, page_text, image, before_send=before_send)
            self.last_call = {"operation": "vision", "usage": {"total_tokens": page}, "attempts": 1}
            return payload

    vision = ConcurrentVision(fail_page=1)
    generator = GenerationService(service, text, vision_client=vision, allow_vision_cloud=True,
                                  vision_concurrency=2)
    job_id = submit(generator, source)["job_id"]
    failed = generator.run(job_id)
    assert failed["state"] == "FAILED" and text.calls == []
    first = failed["progress"]
    assert sorted(vision.calls) == [1, 2] and set(first["visual_pages"]) == {"2"}
    assert first["visual_failures"]["1"]["code"] == "GENERATION_VISUAL_EVIDENCE_REQUIRED"
    assert [first["visual_calls"][str(i)][-1]["usage"]["total_tokens"] for i in (1, 2)] == [1, 2]
    assert count(service.engine, NoteRevision) == 0

    vision.gate = None
    vision.fail_page = None
    generator.resume(job_id)
    done = generator.run(job_id)
    assert done["state"] == "COMPLETED"
    assert vision.calls[-1:] == [1] and len(vision.calls) == 3
    assert done["progress"]["visual_pages"]["2"] == first["visual_pages"]["2"]
    assert not done["progress"]["visual_failures"]
    assert len(done["progress"]["visual_calls"]["1"]) == 2
    assert len(done["progress"]["visual_calls"]["2"]) == 1


def test_visual_dispatch_before_durable_checkpoint_is_replayed_once(visual_generation,monkeypatch):
    service, source, text, vision, generator = visual_generation
    jid = submit(generator, source)["job_id"]
    change = generator.jobs.change

    def crash_before_commit(*args, **kwargs):
        if "1" in (kwargs.get("progress") or {}).get("visual_pages", {}):
            raise ProcessInterrupted()
        return change(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(generator.jobs, "change", crash_before_commit)
        with pytest.raises(ProcessInterrupted):
            generator.run(jid)
    progress=generator.get_job(jid)["progress"]
    assert vision.calls==[1] and not progress.get("visual_pages")
    assert progress["visual_calls"]["1"][-1]["outcome"]=="unknown"
    replacement=FakeVision()
    restarted=restart(service, SectionModel(), replacement)
    restarted.resume(jid)
    done=restarted.run(jid)
    assert done["state"]=="COMPLETED" and replacement.calls==[1,2]
    assert set(done["progress"]["visual_pages"])=={"1","2"}
    assert [r["outcome"] for r in done["progress"]["visual_calls"]["1"]]==["unknown","received"]
    assert count(service.engine,NoteRevision)==1
