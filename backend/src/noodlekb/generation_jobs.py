"""Small durable job ledger; no scheduler, provider retry, or note file writes."""
from copy import deepcopy
from typing import NamedTuple
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from .errors import KnowledgeError
from .generation_contracts import canonical_hash
from .generation_timing import change_clock
from .generation_models import AtomResult, GenerationJob
from .note_operations import now


def record(row):
    result = {name: deepcopy(getattr(row, name)) for name in (
        "job_id", "idempotency_key", "request_digest", "state", "input", "progress", "result", "error_code")}
    return result | {"created_at": row.created_at.isoformat(), "updated_at": row.updated_at.isoformat()}


class BatchNote(NamedTuple):
    current: bool
    full_range: bool
    version: int

    def blocks(self, intent):
        # Old offers and manual batches did not request a second note.
        if intent == "missing":
            return self.current and self.full_range
        return intent != "new"


def batch_notes(session, sources):
    """One representative saved revision per PDF, preferring current, full-range notes."""
    from .models import ParseJob
    from .note_models import Note, NoteRevision

    refs = {item["file_id"]: (item["revision_id"], item["view_id"]) for item in sources}
    rows = session.execute(select(
        Note.source_file_id, NoteRevision.source_revision_id, NoteRevision.source_view_id,
        NoteRevision.source_scope, NoteRevision.version, ParseJob.page_count,
    ).join(NoteRevision, Note.current_revision_id == NoteRevision.revision_id)
      .outerjoin(ParseJob, ParseJob.view_id == NoteRevision.source_view_id)
      .where(Note.source_file_id.in_(refs)))
    result = {}
    for file_id, revision, view, scope, version, pages in rows:
        current = refs[file_id] == (revision, view)
        full = scope == {"page_start": 1, "page_end": pages}
        note = BatchNote(current, full, version)
        if file_id not in result or note > result[file_id]:
            result[file_id] = note
    return result


def _check_batch(session, key, inputs):
    from .models import SourceFile
    from .project_scope import projects, within
    from .workbench_chat_store import turns, threads

    parts = key.split(":")
    project_id = None
    intent = None
    if len(parts) == 3:
        batch = session.execute(select(threads.c.project_id, turns.c.result["batch_sources"])
                                .join(turns).where(turns.c.turn_id == parts[1])).first()
        if batch:
            for ref in batch[1] or []:
                if all(ref.get(k) == inputs[k] for k in ("file_id", "revision_id", "view_id")):
                    project_id = batch.project_id
                    intent = ref.get("generation_intent")
                    break
    elif len(parts) == 5 and parts[1] == "manual":
        project_id = parts[2]
    prefix = session.scalar(select(projects.c.prefix).where(projects.c.id == project_id))
    file = session.get(SourceFile, inputs["file_id"], with_for_update=True)
    if (not prefix or parts[-1] != inputs["file_id"] or not file or file.withdrawn_at
            or file.observed_revision_id != inputs["revision_id"] or not within(file.relative_path, prefix)):
        raise KnowledgeError("PROJECT_SCOPE", "批量生成的清单、项目或来源版本已变化，请重新选择。", 409)
    # Only a server-issued offer can request another note. Recheck after
    # locking the source: a note could have been published since preview.
    existing = batch_notes(session, [inputs]).get(file.file_id)
    if existing and existing.blocks(intent):
        raise KnowledgeError("BATCH_NOTE_EXISTS", "该资料已有符合条件的笔记，请刷新后查看。", 409)


class GenerationJobs:
    def __init__(self, service):
        self.service = service

    def get(self, job_id):
        self.service._require_running()
        with Session(self.service.engine) as session:
            row = session.get(GenerationJob, job_id)
            if row is None:
                raise KnowledgeError("GENERATION_JOB_NOT_FOUND", "找不到生成任务。", 404)
            return record(row)

    def find(self, key):
        self.service._require_running()
        with Session(self.service.engine) as session:
            row = session.scalar(select(GenerationJob).where(GenerationJob.idempotency_key == key))
            if row is None:
                raise KnowledgeError("GENERATION_JOB_NOT_FOUND", "找不到生成任务。", 404)
            return record(row)

    def create(self, key, digest, inputs):
        with self.service.job_transaction() as session:
            row = session.scalar(select(GenerationJob).where(GenerationJob.idempotency_key == key))
            if row is not None:
                if row.request_digest != digest:
                    raise KnowledgeError("IDEMPOTENCY_CONFLICT", "同一幂等键不能用于其他生成输入。", 409)
                return record(row)
            if key.startswith("batch:"):
                _check_batch(session, key, inputs)
                if session.scalar(select(GenerationJob.job_id).where(
                        GenerationJob.input["file_id"].astext == inputs["file_id"],
                        GenerationJob.idempotency_key.startswith("batch:"),
                        GenerationJob.state.in_(("QUEUED", "RUNNING"))).limit(1)):
                    raise KnowledgeError("BATCH_NOTE_EXISTS", "该资料正在生成笔记，请刷新后查看。", 409)
            job_id = str(uuid4())
            row = GenerationJob(job_id=job_id, idempotency_key=key, request_digest=digest,
                state="QUEUED", input=inputs, progress={"material_hash": inputs["material_hash"],
                    "publication_key": "note-generation:" + job_id}, result=None, error_code=None,
                created_at=now(), updated_at=now())
            session.add(row)
            session.flush()
            return record(row)

    def change(self, job_id, *, progress=None, timed_stage=None, **fields):
        with self.service.job_transaction() as session:
            row = session.get(GenerationJob, job_id, with_for_update=True)
            at = now()
            clock = change_clock(row.progress.get("workbench_clock"), new_stage=timed_stage,
                                 state=fields.get("state"), previous_update=row.updated_at, at=at)
            if clock is not None:
                progress = (progress or {}) | {"workbench_clock":clock}
            if progress is not None:
                previous = deepcopy(row.progress)
                updated = previous | deepcopy(progress)
                active = previous.get("active_call")
                if active and (updated.get("active_call") is None
                        or updated.get("attempt_id") != previous.get("attempt_id")
                        or (updated.get("active_call") or {}).get("call_id") != active.get("call_id")):
                    archived = deepcopy(active)
                    archived.setdefault("call_id", "legacy-" + str(uuid4()))
                    archived.setdefault("attempt_id", previous.get("attempt_id", "unknown"))
                    archived.setdefault("usage", "unknown")
                    # An old last_call may belong to another call; never infer usage from it.
                    updated["call_history"] = [*previous.get("call_history", []), archived]
                row.progress = updated
            for key, value in fields.items():
                setattr(row, key, value)
            row.updated_at = at
            session.flush()
            return record(row)

    def reserve_generation_send(self, job_id, attempt, key, *, recovery=False):
        """Reserve an actual send under the same row lock across workers and restarts."""
        from .generation_diagnostics import next_send_budget

        with self.service.job_transaction() as session:
            row = session.get(GenerationJob, job_id, with_for_update=True)
            if row is None or row.state != "RUNNING" or row.progress.get("attempt_id") != attempt:
                raise KnowledgeError("GENERATION_STOPPED", "Generation attempt is no longer current.", 409)
            ledger = dict(row.progress.get("physical_send_budget", {}))
            ledger[key] = next_send_budget(ledger.get(key, {}), attempt, recovery=recovery)
            row.progress = row.progress | {"physical_send_budget": ledger}
            row.updated_at = now()

    def next_job(self):
        with Session(self.service.engine) as session:
            return session.scalar(select(GenerationJob.job_id).where(
                GenerationJob.state.in_(("QUEUED", "RUNNING")),
                (GenerationJob.input["kind"].as_string().not_like("host-%")
                 | GenerationJob.input["kind"].as_string().is_(None))).order_by(
                GenerationJob.created_at, GenerationJob.job_id).limit(1))

    def atom(self, job_id, atom_key, input_hash):
        with Session(self.service.engine) as session:
            row = session.scalar(select(AtomResult).where(AtomResult.job_id == job_id,
                AtomResult.atom_key == atom_key, AtomResult.input_sha256 == input_hash))
            if row is None:
                return None
            if canonical_hash(row.body) != row.content_sha256:
                raise KnowledgeError("GENERATION_ATOM_HASH_MISMATCH", "持久 Atom 校验失败。", 409)
            return deepcopy(row.body) | {"result_id": row.result_id, "result_sha256": row.content_sha256}

    def save_atom(self, job_id, atom_key, input_hash, body, usage, *, attempt_id=None):
        with self.service.job_transaction() as session:
            if attempt_id is not None:
                row = session.get(GenerationJob, job_id, with_for_update=True)
                if row is None or row.state != "RUNNING" or row.progress.get("attempt_id") != attempt_id:
                    raise KnowledgeError("GENERATION_STOPPED", "Writing attempt is no longer current.", 409)
                saved = session.scalar(select(AtomResult).where(AtomResult.job_id == job_id,
                    AtomResult.atom_key == atom_key, AtomResult.input_sha256 == input_hash))
                if saved is not None:
                    if canonical_hash(saved.body) != saved.content_sha256:
                        raise KnowledgeError("GENERATION_ATOM_HASH_MISMATCH", "Stored block failed validation.", 409)
                    return deepcopy(saved.body) | {"result_id": saved.result_id, "result_sha256": saved.content_sha256}
            session.add(AtomResult(result_id=str(uuid4()), job_id=job_id, atom_key=atom_key,
                input_sha256=input_hash, body=body, content_sha256=canonical_hash(body),
                usage=usage, created_at=now()))
        return self.atom(job_id, atom_key, input_hash)
