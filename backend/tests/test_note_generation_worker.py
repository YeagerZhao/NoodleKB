"""Task failures cannot take the single local note consumer out of service."""
from types import SimpleNamespace

import pytest

from noodlekb.errors import KnowledgeError
from noodlekb.jobs.note_generation import NoteGenerationWorker
from noodlekb.notes import NoteService
from test_note_generation import generation, submit
from test_pdf_ingest import pdf_service


class FakeJobs:
    def __init__(self, *keys):
        self.states = {key: "QUEUED" for key in keys}
        self.errors = {}
        self.next_calls = 0

    def next_job(self):
        self.next_calls += 1
        return next((key for key, state in self.states.items() if state in {"QUEUED", "RUNNING"}), None)

    def change(self, job_id, **fields):
        if "state" in fields:
            self.states[job_id] = fields["state"]
        if "error_code" in fields:
            self.errors[job_id] = fields["error_code"]


class ControlledEvent:
    """Exercise the loop's existing wait without real sleeping or threads."""
    def __init__(self, after_wait=lambda: None):
        self.stopped = False
        self.waits = []
        self.after_wait = after_wait

    def is_set(self):
        return self.stopped

    def set(self):
        self.stopped = True

    def wait(self, seconds):
        self.waits.append(seconds)
        self.after_wait()
        return self.stopped


def test_one_rejected_job_does_not_stop_same_consumer():
    jobs = FakeJobs("bad", "good")
    calls = []
    def run(job_id):
        calls.append(job_id)
        if job_id == "bad":
            raise KnowledgeError("GENERATION_PUBLICATION_CONFLICT", "Controlled conflict", 409)
        jobs.change(job_id, state="COMPLETED")
        worker._shutdown.set()
    worker = NoteGenerationWorker(SimpleNamespace(jobs=jobs, run=run))
    worker._loop()
    assert calls == ["bad", "good"]
    assert jobs.states == {"bad": "FAILED", "good": "COMPLETED"}
    assert jobs.errors["bad"] == "GENERATION_PUBLICATION_CONFLICT"


def test_busy_consumer_waits_without_failing_task_then_continues():
    jobs = FakeJobs("good")
    calls = []
    def run(job_id):
        calls.append(job_id)
        if len(calls) == 1:
            raise KnowledgeError("GENERATION_BUSY", "Controlled lock contention", 409)
        jobs.change(job_id, state="COMPLETED")
        worker._shutdown.set()
    worker = NoteGenerationWorker(SimpleNamespace(jobs=jobs, run=run))
    event = ControlledEvent()
    worker._shutdown = event
    worker._loop()
    assert calls == ["good", "good"]
    assert event.waits == [0.5]
    assert jobs.states["good"] == "COMPLETED" and not jobs.errors


def test_service_unavailable_stops_without_reclassifying_queued_job():
    jobs = FakeJobs("first", "second")
    def run(job_id):
        raise KnowledgeError("SERVICE_NOT_READY", "Controlled unavailable service", 503)
    worker = NoteGenerationWorker(SimpleNamespace(jobs=jobs, run=run))
    worker._loop()
    assert jobs.next_calls == 1
    assert jobs.states == {"first": "QUEUED", "second": "QUEUED"}
    assert not jobs.errors


def test_unknown_job_error_is_recorded_then_next_job_can_finish():
    jobs = FakeJobs("bad", "good")
    def run(job_id):
        if job_id == "bad":
            raise RuntimeError("Controlled provider/application failure")
        jobs.change(job_id, state="COMPLETED")
    worker = NoteGenerationWorker(SimpleNamespace(jobs=jobs, run=run))
    assert worker.run_once()
    assert worker.run_once()
    assert jobs.states == {"bad": "FAILED", "good": "COMPLETED"}
    assert jobs.errors["bad"] == "GENERATION_EXECUTION_UNKNOWN"



def test_unloadable_queue_stops_instead_of_looping_or_logging_private_error(caplog):
    def unavailable():
        raise RuntimeError("private-driver-detail")
    worker = NoteGenerationWorker(SimpleNamespace(jobs=SimpleNamespace(next_job=unavailable)))
    event = ControlledEvent(after_wait=lambda: pytest.fail("must not retry an unrecorded store failure"))
    worker._shutdown = event
    worker._loop()
    assert event.waits == []
    assert "private-driver-detail" not in caplog.text


def test_stopping_consumer_does_not_take_another_job():
    jobs = FakeJobs("queued")
    worker = NoteGenerationWorker(SimpleNamespace(jobs=jobs, run=lambda _: pytest.fail("must not run")))
    worker.stop()
    assert not worker.run_once()
    assert jobs.next_calls == 0 and jobs.states["queued"] == "QUEUED"


def test_same_worker_finishes_second_job_after_real_publication_conflict(generation):
    generator, service, source, model, knowledge = generation
    first = submit(generation, "conflicting-job", "notes/conflicting.md")
    NoteService(service).create_note(idempotency_key=first["progress"]["publication_key"],
        relative_path="notes/unrelated.md", title="Separate human note", markdown="# Separate note\n",
        source_file_id=source["file_id"], source_revision_id=source["revision_id"],
        source_view_id=source["view_id"], source_scope={"page_start": 1, "page_end": 1})
    second = submit(generation, "healthy-job", "notes/healthy.md")
    worker = NoteGenerationWorker(generator)
    assert worker.run_once()
    assert generator.get_job(first["job_id"])["state"] == "FAILED"
    assert worker.run_once()
    done = generator.get_job(second["job_id"])
    assert done["state"] == "COMPLETED", done
    saved = NoteService(service).read_note(done["result"]["note_id"])
    assert (knowledge / "notes/healthy.md").read_text(encoding="utf-8") == saved["markdown"]
    assert saved["source_revision_id"] == source["revision_id"]
