"""Durable workbench turns. One bounded lease per thread, no worker queue."""
from hashlib import sha256
import json
from uuid import uuid4

from sqlalchemy import (
    Column, DateTime, ForeignKey, Integer, String, Table, Text, UniqueConstraint,
    func, insert, select, update,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from .access import require_read
from .errors import KnowledgeError
from .generation_models import GenerationJob
from .models import Base, FileRevision, ParsedView

threads = Table(
    "workbench_chat_threads", Base.metadata,
    Column("thread_id", String(36), primary_key=True),
    Column("owner_id", String(72), nullable=False),
)
turns = Table(
    "workbench_chat_turns", Base.metadata,
    Column("turn_id", String(36), primary_key=True),
    Column("thread_id", String(36), ForeignKey(threads.c.thread_id), nullable=False, index=True),
    Column("owner_id", String(72), nullable=False),
    Column("client_turn_id", String(64), nullable=False),
    Column("fingerprint", String(64), nullable=False),
    Column("scope", JSONB, nullable=False),
    Column("question", Text, nullable=False),
    Column("status", String(24), nullable=False),
    Column("stage", String(24), nullable=False),
    Column("execution_id", String(36), nullable=False),
    Column("lease_expires_at", DateTime(timezone=True), nullable=False),
    Column("sequence", Integer, nullable=False),
    Column("events", JSONB, nullable=False),
    Column("result", JSONB),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)
turns.append_constraint(UniqueConstraint("owner_id", "client_turn_id", name="uq_workbench_chat_owner_turn"))


class ExecutionEnded(Exception):
    pass


LEASE_SECONDS = 120
ACTIVE = "running"
CHAT_GENERATION_PREFIX = "chat-gen:"
TERMINAL = {
    "answered", "partial", "found", "no_matches", "insufficient", "needs_clarification", "unsupported",
    "forbidden", "failed", "interrupted", "edit_preview", "generation_ready", "organization",
}


def owner(actor):
    return "owner" if actor.is_owner else "reader:" + actor.client_id


def missing():
    return KnowledgeError("CHAT_NOT_FOUND", "找不到这段会话或轮次。", 404)


def authorized(session, actor, scope):
    for file_id, revision_id, view_id in scope:
        valid = session.scalar(select(ParsedView.view_id).join(
            FileRevision, FileRevision.revision_id == ParsedView.revision_id,
        ).where(ParsedView.view_id == view_id, FileRevision.revision_id == revision_id,
                FileRevision.file_id == file_id))
        if not valid:
            raise KnowledgeError("FILE_NOT_FOUND", "找不到可访问的资料版本。", 404)
        require_read(session, actor, file_id, revision_id, view_id)


def project(session, actor, row):
    data = {key: row[key] for key in ("thread_id", "turn_id", "status", "stage", "sequence")}
    try:
        authorized(session, actor, row["scope"])
    except KnowledgeError:
        return {**data, "status": "forbidden", "question": None, "result": None}
    result = row["result"]
    if row["status"] == "generation_ready":
        # The durable job key is the link. No second write after accepting a job.
        key = CHAT_GENERATION_PREFIX + row["turn_id"]
        job_id = session.scalar(select(GenerationJob.job_id).where(GenerationJob.idempotency_key == key))
        result = {**result, "generation": {**result["generation"], "turn_id": row["turn_id"],
                                          "key": key, "job_id": job_id}}
    return {**data, "question": row["question"], "result": result, "source_count": len(row["scope"])}


def _event(seq, stage, **fields):
    return {"sequence": seq, "stage": stage, **fields}


def _expire(session, condition):
    # A read discovers expired work without stealing or replaying an LLM call.
    session.execute(update(turns).where(
        condition, turns.c.status == ACTIVE, turns.c.lease_expires_at <= func.clock_timestamp(),
    ).values(status="interrupted", stage="interrupted", sequence=turns.c.sequence + 1))


def _one(session, condition):
    return session.execute(select(turns).where(condition)).mappings().first()


class ChatStore:
    def __init__(self, engine):
        self.engine = engine

    def submit(self, actor, thread_id, client_turn_id, question, scope, allow_generation_cloud=False, *, browse_scope=None, resolve_scope=None, edit_target=None, authorized_preset=None, resolve_task=None, context_key=None):
        actor_id = owner(actor)
        identity = [thread_id, question, scope if browse_scope is None else browse_scope]
        if allow_generation_cloud:
            identity.append(True)
        if edit_target:
            identity.append({"edit": edit_target})
        if context_key:
            identity.append(context_key)
        if authorized_preset:
            # Preserve existing query-only receipts across upgrades. Enhanced adds permissions.
            identity.append({"query_cloud": True})
            if authorized_preset == "enhanced":
                identity.append({"preset": "enhanced"})
        fingerprint = sha256(json.dumps(identity, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
        with Session(self.engine) as session, session.begin():
            # Same client's retry serializes before any thread can be created.
            # A hash collision can only delay unrelated submissions, never merge them.
            session.execute(select(func.pg_advisory_xact_lock(
                func.hashtextextended(f"workbench-chat:{actor_id}:{client_turn_id}", 0))))
            by_key = (turns.c.owner_id == actor_id) & (turns.c.client_turn_id == client_turn_id)
            _expire(session, by_key)
            prior = _one(session, by_key)
            if prior:
                if prior["fingerprint"] != fingerprint:
                    raise KnowledgeError("CHAT_RETRY_CONFLICT", "此重试编号已用于不同的问题或范围。", 409)
                return project(session, actor, prior), None
            if resolve_scope is not None:
                scope = resolve_scope()
            if scope:
                authorized(session, actor, scope)
            if thread_id:
                locked = session.scalar(select(threads.c.thread_id).where(
                    threads.c.thread_id == thread_id, threads.c.owner_id == actor_id,
                ).with_for_update())
                if locked is None:
                    raise missing()
                in_thread = turns.c.thread_id == thread_id
                _expire(session, in_thread)
                if session.scalar(select(turns.c.turn_id).where(in_thread, turns.c.status == ACTIVE).limit(1)):
                    raise KnowledgeError("CHAT_THREAD_BUSY", "这段会话还有一轮正在处理。", 409)
            else:
                thread_id = str(uuid4())
                session.execute(insert(threads).values(thread_id=thread_id, owner_id=actor_id))
            context = None
            if resolve_task is not None:
                scope, task = resolve_task(session, thread_id, scope)
                context = {"task": task}
            turn_id, execution_id = str(uuid4()), str(uuid4())
            row = session.execute(insert(turns).values(
                thread_id=thread_id, turn_id=turn_id, owner_id=actor_id, client_turn_id=client_turn_id,
                fingerprint=fingerprint, question=question, scope=scope, status=ACTIVE, stage="accepted", result=context,
                sequence=1, events=[_event(1, "accepted")], execution_id=execution_id,
                lease_expires_at=func.clock_timestamp() + func.make_interval(0, 0, 0, 0, 0, 0, LEASE_SECONDS),
            ).returning(turns)).mappings().one()
            return project(session, actor, row), execution_id

    def history(self, actor, thread_id):
        with Session(self.engine) as session, session.begin():
            if not session.scalar(select(threads.c.thread_id).where(
                threads.c.thread_id == thread_id, threads.c.owner_id == owner(actor),
            )):
                raise missing()
            criterion = turns.c.thread_id == thread_id
            _expire(session, criterion)
            rows = session.execute(select(turns).where(criterion).order_by(
                turns.c.created_at.desc(), turns.c.turn_id.desc()).limit(50)).mappings().all()
            return [project(session, actor, row) for row in reversed(rows)]

    def read_receipt(self, actor, client_turn_id):
        with Session(self.engine) as session, session.begin():
            lookup = (turns.c.client_turn_id == client_turn_id) & (turns.c.owner_id == owner(actor))
            _expire(session, lookup)
            row = _one(session, lookup)
            if row is None:
                raise missing()
            return project(session, actor, row)

    def execution_scope(self, actor, turn_id):
        with Session(self.engine) as session:
            row = _one(session, (turns.c.turn_id == turn_id) & (turns.c.owner_id == owner(actor)))
            if row is None:
                raise missing()
            return tuple(map(tuple, row["scope"]))

    def model_history(self, actor, thread_id, turn_id, scope):
        allowed = set(scope)
        with Session(self.engine) as session, session.begin():
            authorized(session, actor, scope)
            rows = session.execute(select(turns).where(
                turns.c.thread_id == thread_id, turns.c.owner_id == owner(actor),
                turns.c.turn_id != turn_id, turns.c.status.in_(("answered", "partial")),
            ).order_by(turns.c.created_at.desc(), turns.c.turn_id.desc()).limit(8)).mappings().all()
            return [{"question": row["question"], "answer": "\n".join(
                p["text"] for p in row["result"]["paragraphs"])[:2000]}
                for row in reversed(rows) if set(map(tuple, row["scope"])) <= allowed]

    def last_plan(self, actor, thread_id):
        """Only a server-recorded receipt in this owner's thread can bind a follow-up."""
        if not actor.is_owner:
            return None
        with Session(self.engine) as session:
            row = session.execute(select(turns.c.result, turns.c.scope).where(
                turns.c.owner_id == owner(actor), turns.c.thread_id == thread_id,
                turns.c.status.not_in((ACTIVE, "forbidden")),
                turns.c.result["organization"]["plan_id"].astext.is_not(None),
            ).order_by(turns.c.created_at.desc(), turns.c.turn_id.desc()).limit(1)).first()
            if row:
                authorized(session, actor, row.scope)
                org = row.result["organization"]
                return org["plan_id"], tuple(map(tuple, row.scope)) if org.get("selected") else ()

    def bind_context(self, actor, turn_id, execution_id, organization, scope):
        """Checkpoint a tool receipt before continuing. Never replay a filesystem write."""
        with Session(self.engine) as session, session.begin():
            authorized(session, actor, scope)
            changed = session.execute(update(turns).where(
                turns.c.owner_id == owner(actor), turns.c.turn_id == turn_id,
                turns.c.execution_id == execution_id, turns.c.status == ACTIVE,
                turns.c.lease_expires_at > func.clock_timestamp(),
            ).values(scope=scope, result={"organization": organization}))
            if not changed.rowcount:
                raise ExecutionEnded

    def read(self, actor, turn_id, after=None):
        with Session(self.engine) as session, session.begin():
            criterion = (turns.c.turn_id == turn_id) & (turns.c.owner_id == owner(actor))
            _expire(session, criterion)
            row = _one(session, criterion)
            if row is None:
                raise missing()
            public = project(session, actor, row)
            if after is None:
                return public
            # Stage events carry no source or answer text. Final content uses GET.
            if public["status"] == "forbidden":
                return public, [_event(max(after + 1, row["sequence"]), "forbidden")]
            events = row["events"]
            if row["status"] == "interrupted":
                events = events + [_event(row["sequence"], "interrupted")]
            return public, [event for event in events if event["sequence"] > after]

    def guard(self, actor, turn_id, execution_id):
        with Session(self.engine) as session:
            row = _one(session, (turns.c.turn_id == turn_id) & (turns.c.owner_id == owner(actor)) &
                       (turns.c.execution_id == execution_id) & (turns.c.status == ACTIVE) &
                       (turns.c.lease_expires_at > func.clock_timestamp()))
            if row is None:
                raise ExecutionEnded
            authorized(session, actor, row["scope"])

    def advance(self, actor, turn_id, execution_id, stage, *, result=None, timing=None):
        lease = (turns.c.turn_id == turn_id) & (turns.c.owner_id == owner(actor)) & (
            turns.c.execution_id == execution_id) & (turns.c.status == ACTIVE)
        with Session(self.engine) as session, session.begin():
            _expire(session, lease)
            row = _one(session, lease)
            if row is None:
                return False
            if stage != "forbidden":
                authorized(session, actor, row["scope"])
            seq = row["sequence"] + 1
            terminal = stage in TERMINAL
            fields = {"timing": timing} if timing is not None else {}
            change = session.execute(update(turns).where(
                lease, turns.c.sequence == row["sequence"], turns.c.lease_expires_at > func.clock_timestamp(),
            ).values(stage=stage, sequence=seq, status=stage if terminal else ACTIVE,
                     result=result if terminal else row["result"], events=row["events"] + [_event(seq, stage, **fields)]))
            return change.rowcount == 1
