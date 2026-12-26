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
from .organization_store import plans
from .workbench_agent_context import HISTORY_WINDOW

threads = Table(
    "workbench_chat_threads", Base.metadata,
    Column("project_id", String(36)),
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
    Column("agent", JSONB),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)
turns.append_constraint(UniqueConstraint("owner_id", "client_turn_id", name="uq_workbench_chat_owner_turn"))


class ExecutionEnded(Exception):
    pass


LEASE_SECONDS = 120
ACTIVE = "running"
CHAT_GENERATION_PREFIX = "chat-gen:"
# A turn checkpoints the proposed ID before it builds the plan. Only published
# plans are receipts. A cancellation must still shadow older executable plans.
_PUBLISHED_PLANS = select(plans.c.plan_id).where(plans.c.state.in_(("READY", "REJECTED")))
TERMINAL = {
    "answered", "partial", "found", "no_matches", "insufficient", "needs_clarification", "unsupported",
    "forbidden", "failed", "interrupted", "edit_preview", "generation_ready", "organization", "task_status",
    "index_ready", "preparation_ready",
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


def authorize_turn(session, actor, row):
    scope = row["scope"]
    authorized(session, actor, scope)
    preparing = (row.get("result") or {}).get("prepare_sources")
    if scope or preparing:
        from .project_chat import check_preparation_sources, check_project_scope
        from .project_scope import projects
        prefix = session.scalar(select(projects.c.prefix).join(threads, threads.c.project_id == projects.c.id)
                                .where(threads.c.thread_id == row["thread_id"]))
        if preparing:
            if not prefix or not actor.is_owner:
                raise missing()
            check_preparation_sources(session, prefix, preparing)
        if prefix:
            try:
                check_project_scope(session, prefix, scope)
            except KnowledgeError:
                raise KnowledgeError("PROJECT_SCOPE", "资料已移出当前项目。", 403) from None


def _superseded(session, row):
    return session.scalar(select(turns.c.turn_id).where(
        turns.c.thread_id == row.thread_id, turns.c.turn_id != row.turn_id,
        turns.c.created_at >= row.created_at,
    ).limit(1)) is not None


def _project_plan(session, row, result):
    """Project only the human-readable fields of an authorized, frozen proposal."""
    plan = result.get("project_suggestion")
    proposal = result.get("project_proposal") or {}
    confirming = proposal.get("plan_id") == row["turn_id"]
    if confirming:
        # Adoption rechecks collisions. Show the actual pending destinations,
        # never the earlier model suggestions or a new classification.
        plan = session.scalar(select(plans.c.data).where(
            plans.c.plan_id == row["turn_id"], plans.c.state == "READY",
            plans.c.data["project_approval"].astext == proposal["project_id"]))
    if not plan or not plan.get("project_prefix") or not plan.get("items"):
        return None
    prefix = plan["project_prefix"] + "/"
    scope = set(map(tuple, row["scope"]))
    items = []
    for item in plan["items"]:
        if ((item["file_id"], item["revision_id"], item["view_id"]) not in scope
                or not item["from_path"].startswith(prefix)):
            return None
        entry = dict(path=item["from_path"].removeprefix(prefix), reason=item["reason"])
        if item.get("to_path") and (item["status"] == "ready" or (
                not confirming and item["status"] == "suggested")):
            if not item["to_path"].startswith(prefix):
                return None
            entry["folder"] = item["to_path"].removeprefix(prefix).rpartition("/")[0] or "项目根目录"
        items.append(entry)
    view = dict(phase="confirm" if confirming else "suggest", items=items, notices=[])
    if not confirming:
        view["notices"] = plan.get("preview_notices", [])
        if "preview_notices" not in plan or plan.get("preview_incomplete"):
            # Older snapshots did not retain inventory exceptions separately.
            view["inventory"] = result.get("project_message")
    return view


def project(session, actor, row):
    data = {key: row[key] for key in ("thread_id", "turn_id", "status", "stage", "sequence")}
    try:
        authorize_turn(session, actor, row)
    except KnowledgeError:
        return {**data, "status": "forbidden", "question": None, "result": None}
    result = row["result"]
    if result and actor.is_owner and row["status"] == "task_status":
        if view := _project_plan(session, row, result):
            result = dict(result, project_plan=view)
    if result and "project_suggestion" in result:
        # Private source identities bind later adoption. Clients only need the visible proposal.
        result = {k: v for k, v in result.items() if k != "project_suggestion"}
    if result and row["status"] in ("failed", "interrupted"):
        # Keep a completed move when its follow-up answer failed. Suppress a
        # reservation that never produced a plan, including in pre-fix history.
        plan_id = result.get("organization", {}).get("plan_id")
        if plan_id and not session.scalar(_PUBLISHED_PLANS.where(plans.c.plan_id == plan_id)):
            result = {key: value for key, value in result.items() if key != "organization"} or None
    if result and result.get("batch_sources") and (row.get("agent") or {}).get("batch"):
        selected = row["agent"]["batch"]
        result = dict(result, batch_sources=[
            dict(s, confirmed_path=selected[s["file_id"]]["relative_path"],
                 confirmed_kind=selected[s["file_id"]]["document_kind"])
            for s in result["batch_sources"] if s["file_id"] in selected
        ])
    if row["status"] == "generation_ready":
        # The durable job key is the link. No second write after accepting a job.
        key = CHAT_GENERATION_PREFIX + row["turn_id"]
        job_id = session.scalar(select(GenerationJob.job_id).where(GenerationJob.idempotency_key == key))
        result = {**result, "generation": {**result["generation"], "turn_id": row["turn_id"],
                                          "key": key, "job_id": job_id}}
    if row["status"] == "interrupted" and (row.get("agent") or {}).get("spec") and actor.is_owner:
        data["resumable"] = not _superseded(session, row)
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


def _latest_plan_turn(actor, thread_id):
    return select(turns).where(
        turns.c.owner_id == owner(actor), turns.c.thread_id == thread_id,
        turns.c.status.not_in((ACTIVE, "forbidden")),
        turns.c.result["organization"]["plan_id"].astext.in_(_PUBLISHED_PLANS),
    ).order_by(turns.c.created_at.desc(), turns.c.turn_id.desc()).limit(1)


def last_focus(session, actor, thread_id, turn_id=None):
    """A comparison only. A historical scope never grants read access."""
    scope = session.scalar(select(turns.c.scope).where(
        turns.c.owner_id == owner(actor), turns.c.thread_id == thread_id, turns.c.turn_id != turn_id,
        func.jsonb_array_length(turns.c.scope) > 0,
    ).order_by(turns.c.created_at.desc(), turns.c.turn_id.desc()).limit(1))
    return tuple(map(tuple, scope or ()))


class ChatStore:
    def __init__(self, engine):
        self.engine = engine

    def submit(self, actor, thread_id, client_turn_id, question, scope, allow_generation_cloud=False, *, browse_scope=None, resolve_scope=None, edit_target=None, authorized_preset=None, resolve_task=None, context_key=None, project_id=None):
        actor_id = owner(actor)
        identity = [thread_id, question, scope if browse_scope is None else browse_scope]
        if project_id:
            identity.append({"project": project_id})
        if allow_generation_cloud:
            identity.append(True)
        if edit_target:
            identity.append({"edit": edit_target})
        if context_key:
            identity.append(context_key)
        if authorized_preset:
            # Preserve existing query-only receipts across upgrades. Enhanced adds permissions.
            identity.append({"query_cloud": True})
            if authorized_preset in {"enhanced", "auto"}:
                identity.append({"preset": authorized_preset})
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
                    threads.c.thread_id == thread_id, threads.c.owner_id == actor_id, threads.c.project_id == project_id,
                ).with_for_update())
                if locked is None:
                    raise missing()
                in_thread = turns.c.thread_id == thread_id
                _expire(session, in_thread)
                if session.scalar(select(turns.c.turn_id).where(in_thread, turns.c.status == ACTIVE).limit(1)):
                    raise KnowledgeError("CHAT_THREAD_BUSY", "这段会话还有一轮正在处理。", 409)
            else:
                thread_id = str(uuid4())
                session.execute(insert(threads).values(thread_id=thread_id, owner_id=actor_id, project_id=project_id))
            context = None
            if resolve_task is not None:
                scope, task = resolve_task(session, thread_id, scope)
                context = {"task": task}
            if project_id:
                from .project_chat import check_project_scope
                from .project_scope import projects
                prefix = session.scalar(select(projects.c.prefix).where(projects.c.id == project_id))
                if not prefix:
                    raise missing()
                check_project_scope(session, prefix, scope)
            turn_id, execution_id = str(uuid4()), str(uuid4())
            row = session.execute(insert(turns).values(
                thread_id=thread_id, turn_id=turn_id, owner_id=actor_id, client_turn_id=client_turn_id,
                fingerprint=fingerprint, question=question, scope=scope, status=ACTIVE, stage="accepted", result=context,
                sequence=1, events=[_event(1, "accepted")], execution_id=execution_id,
                lease_expires_at=func.clock_timestamp() + func.make_interval(0, 0, 0, 0, 0, 0, LEASE_SECONDS),
            ).returning(turns)).mappings().one()
            return project(session, actor, row), execution_id


    def claim(self, actor, turn_id):
        """A recovery is explicit. A duplicate submit or refresh only reads."""
        if not actor.is_owner:
            raise missing()
        with Session(self.engine) as session, session.begin():
            key = (turns.c.turn_id == turn_id) & (turns.c.owner_id == owner(actor))
            original = _one(session, key)
            if original is None:
                raise missing()
            thread = session.execute(select(threads).where(
                threads.c.thread_id == original.thread_id, threads.c.owner_id == owner(actor)
            ).with_for_update()).mappings().one()
            in_thread = turns.c.thread_id == original.thread_id
            _expire(session, in_thread)
            row = _one(session, key)
            authorize_turn(session, actor, row)
            if row.status != "interrupted":
                return project(session, actor, row), None, None
            spec = (row.agent or {}).get("spec")
            if not spec:
                raise KnowledgeError("CHAT_CONTINUE_MISSING", "没有可恢复的执行记录。", 409)
            if _superseded(session, row):
                raise KnowledgeError("CHAT_RETRY_CONFLICT", "会话已有新指令，请核实原任务后再操作。", 409)
            execution = str(uuid4())
            new = session.execute(update(turns).where(key, turns.c.status == "interrupted").values(
                status=ACTIVE, stage="resolving", execution_id=execution, sequence=row.sequence + 1,
                lease_expires_at=func.clock_timestamp() + func.make_interval(0, 0, 0, 0, 0, 0, LEASE_SECONDS),
                events=row.events + [_event(row.sequence + 1, "resolving")],
            ).returning(turns)).mappings().one()
            return project(session, actor, new), execution, dict(spec, project_id=thread.project_id)

    def history(self, actor, thread_id):
        with Session(self.engine) as session, session.begin():
            if not session.scalar(select(threads.c.thread_id).where(
                threads.c.thread_id == thread_id, threads.c.owner_id == owner(actor),
            )):
                raise missing()
            criterion = turns.c.thread_id == thread_id
            _expire(session, criterion)
            # Keep unresolved decisions reachable even after 50 later turns.
            # Read them and the latest plan in the same snapshot as the window.
            recent = select(turns.c.turn_id).where(criterion).order_by(
                turns.c.created_at.desc(), turns.c.turn_id.desc()).limit(50)
            visible = turns.c.turn_id.in_(recent)
            if actor.is_owner:
                latest = _latest_plan_turn(actor, thread_id).with_only_columns(turns.c.turn_id)
                visible |= turns.c.turn_id == latest.scalar_subquery()
                visible |= ((turns.c.status == "edit_preview") &
                            (turns.c.result["proposal"]["state"].astext == "pending"))
                visible |= ((turns.c.status == "generation_ready") &
                            (turns.c.result["continuation"]["state"].astext == "waiting"))
            rows = session.execute(select(turns).where(criterion, visible).order_by(
                turns.c.created_at.desc(), turns.c.turn_id.desc())).mappings().all()
            return [project(session, actor, row) for row in reversed(rows)]

    def read_receipt(self, actor, client_turn_id):
        with Session(self.engine) as session, session.begin():
            lookup = (turns.c.client_turn_id == client_turn_id) & (turns.c.owner_id == owner(actor))
            _expire(session, lookup)
            row = _one(session, lookup)
            if row is None:
                raise missing()
            return project(session, actor, row)

    def followup_target(self, actor, origin):
        with Session(self.engine) as session:
            row = _one(session, (turns.c.owner_id == owner(actor)) & (turns.c.turn_id == origin))
            if not row or row["status"] != "generation_ready":
                return None
            target = row["result"].get("continuation", {})
            if target.get("state") != "waiting" or not target.get("auto"):
                return None
            authorize_turn(session, actor, row)
            project_id = session.scalar(select(threads.c.project_id).where(threads.c.thread_id == row["thread_id"]))
            return row["thread_id"], tuple(map(tuple, row["scope"])), project_id

    def execution_scope(self, actor, turn_id):
        with Session(self.engine) as session:
            row = _one(session, (turns.c.turn_id == turn_id) & (turns.c.owner_id == owner(actor)))
            if row is None:
                raise missing()
            return tuple(map(tuple, row["scope"]))

    def model_history(self, actor, thread_id, turn_id, scope, *, root_id=None):
        """Only a project-root conversation may retain its history after adding files."""
        if not scope:
            return []
        with Session(self.engine) as session, session.begin():
            authorize_turn(session, actor, {"thread_id": thread_id, "scope": scope})
            same = (turns.c.thread_id == thread_id) & (turns.c.owner_id == owner(actor)) & (
                turns.c.turn_id != turn_id)
            order = (turns.c.created_at.desc(), turns.c.turn_id.desc())
            previous = session.scalar(select(turns.c.turn_id).where(same).order_by(*order).limit(1))
            snapshot = [list(ref) for ref in scope]
            compatible = turns.c.scope == snapshot
            if root_id and actor.is_owner:
                same &= turns.c.thread_id.in_(select(threads.c.thread_id).where(
                    threads.c.project_id == root_id, threads.c.owner_id == owner(actor)))
                # Filter before LIMIT. Losing even one original file, revision or view
                # invalidates the entire turn, including prose about uncited material.
                compatible = (turns.c.scope != []) & turns.c.scope.contained_by(snapshot)
            rows = session.execute(select(
                turns.c.turn_id, turns.c.scope, turns.c.question, turns.c.result["paragraphs"].label("paragraphs"),
                turns.c.result["evidence"].label("evidence"), turns.c.result["trace"]["decisions"].label("decisions")
            ).where(same, compatible,
                    turns.c.status.in_(("answered", "partial")))
                .order_by(*order).limit(HISTORY_WINDOW)).mappings().all()
            positions = {ref: i for i, ref in enumerate(scope, 1)}
            history = []
            for row in reversed(rows):
                # JSONB containment is order-insensitive. Verify exact triples and
                # remap each old document number through its pinned identity.
                old = [tuple(ref) for ref in row["scope"]]
                if any(ref not in positions for ref in old):
                    continue
                focus = next((d["focus"] for d in reversed(row["decisions"] or []) if d.get("focus")), [])
                history.append({"question": row["question"], "answer": "\n".join(
                    p["text"] for p in row["paragraphs"] or ()),
                    "immediate": row["turn_id"] == previous, "evidence": row["evidence"],
                    "focus": [positions[old[i - 1]] for i in focus if type(i) is int and 1 <= i <= len(old)]})
            return history

    def last_focus(self, actor, thread_id, turn_id):
        with Session(self.engine) as session:
            return last_focus(session, actor, thread_id, turn_id)

    def last_plan(self, actor, thread_id):
        """Only a server-recorded receipt in this owner's thread can bind a follow-up."""
        if not actor.is_owner:
            return None
        with Session(self.engine) as session:
            row = session.execute(
                _latest_plan_turn(actor, thread_id).with_only_columns(turns.c.result, turns.c.scope)
            ).first()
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
            ).values(scope=scope, result={"organization": organization} if organization else None))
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
            authorize_turn(session, actor, row)

    def advance(self, actor, turn_id, execution_id, stage, *, result=None, timing=None):
        lease = (turns.c.turn_id == turn_id) & (turns.c.owner_id == owner(actor)) & (
            turns.c.execution_id == execution_id) & (turns.c.status == ACTIVE)
        with Session(self.engine) as session, session.begin():
            _expire(session, lease)
            row = _one(session, lease)
            if row is None:
                return False
            if stage != "forbidden":
                authorize_turn(session, actor, row)
            seq = row["sequence"] + 1
            terminal = stage in TERMINAL
            fields = {"timing": timing} if timing is not None else {}
            if terminal and row["agent"]:
                # The published result now owns the content. Keep only the
                # interrupt kind so HTTP approvals can find their graph.
                fields_to_clear = {"agent": {"waiting": row["agent"].get("waiting")}}
            else:
                fields_to_clear = {}
            change = session.execute(update(turns).where(
                lease, turns.c.sequence == row["sequence"], turns.c.lease_expires_at > func.clock_timestamp(),
            ).values(**fields_to_clear, stage=stage, sequence=seq, status=stage if terminal else ACTIVE,
                     result=result if terminal else row["result"], events=row["events"] + [_event(seq, stage, **fields)]))
            # Consume the original request atomically with its child result. A lost
            # reply must never leave an apparently runnable second preview.
            continuation = (result or {}).get("continuation") if terminal else None
            if change.rowcount and continuation and continuation["origin_turn_id"] != turn_id:
                origin = turns.c.turn_id == continuation["origin_turn_id"]
                original = session.scalar(select(turns.c.result).where(
                    origin, turns.c.thread_id == row["thread_id"], turns.c.owner_id == owner(actor),
                    turns.c.result["continuation"]["state"].astext == "waiting",
                ).with_for_update())
                if original is None:
                    raise ExecutionEnded
                session.execute(update(turns).where(origin).values(
                    result={**original, "continuation": continuation | {"followup_turn_id": turn_id}}))
            return change.rowcount == 1
