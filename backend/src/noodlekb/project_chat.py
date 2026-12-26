"""Bind project conversations to server-owned scopes and actual operation receipts."""
from time import monotonic

from pydantic import Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .errors import KnowledgeError
from .generation_jobs import batch_notes
from .generation_models import GenerationJob
from .models import SourceFile, ParsedView
from .note_models import Note
from .project_scope import get_project, within
from .retrieval import _scope_conditions
from .workbench_chat_evidence import MAX_SCOPE_SNAPSHOT
from .workbench_chat_graph import Contract
from .workbench_chat_store import authorized, threads, turns, owner


class Selection(Contract):
    selected: list[int] = Field(max_length=MAX_SCOPE_SNAPSHOT)


def generation_scopes(service, selector, *, file_ids=None):
    """Keep preparation candidates separate from the fixed parsed views used for generation."""
    conditions = _scope_conditions(selector)
    if file_ids is not None:
        conditions.append(SourceFile.file_id.in_(file_ids))
    with Session(service.engine) as db:
        files = db.scalars(select(SourceFile).where(
            *conditions, SourceFile.kind == "PDF", SourceFile.withdrawn_at.is_(None),
            SourceFile.observation_error.is_(None), SourceFile.observed_revision_id.is_not(None),
        ).order_by(SourceFile.file_id).limit(MAX_SCOPE_SNAPSHOT + 1)).all()
        if len(files) > MAX_SCOPE_SNAPSHOT:
            raise KnowledgeError("CHAT_SCOPE_TOO_LARGE", "请缩小范围后选择 PDF。", 422)
        result, pending = [], []
        for file in files:
            if file.status not in {"PARSED", "READY"}:
                pending.append(dict(file_id=file.file_id, revision_id=file.observed_revision_id,
                                    relative_path=file.relative_path, kind="PDF"))
                continue
            view = service._default_parsed_view(db, file.observed_revision_id, file.kind)
            if view.status == "PARSED":
                result.append((file.file_id, file.observed_revision_id, view.view_id))
        return tuple(result), tuple(pending)


def check_preparation_sources(db, prefix, sources):
    """Preparation has no view yet. Pin the registered path as well as identity and revision."""
    refs = {(s["file_id"], s["revision_id"], s["relative_path"]) for s in sources}
    current = db.execute(select(SourceFile.file_id, SourceFile.observed_revision_id,
                                SourceFile.relative_path).where(
        SourceFile.file_id.in_([ref[0] for ref in refs]), SourceFile.kind == "PDF",
        SourceFile.path_key.startswith(prefix.casefold() + "/", autoescape=True),
        SourceFile.withdrawn_at.is_(None), SourceFile.observation_error.is_(None)))
    if set(current) != refs:
        raise KnowledgeError("PROJECT_SOURCE_CHANGED", "准备清单中的 PDF 已变化或已移出，请重新选择。", 409)


def batch_after_preparation(service, actor, project_id, receipt):
    """Resolve only the PDFs on the original receipt, preserving the user's selection order."""
    from .access import AccessService

    if not actor.is_owner:
        raise KnowledgeError("OWNER_REQUIRED", "项目对话仅本人可用。", 403)
    prefix = get_project(service, project_id)["prefix"]
    sources = receipt["prepare_sources"]
    access = AccessService(service, "")
    with Session(service.engine) as db:
        check_preparation_sources(db, prefix, sources)
        selected = []
        for item in sources:
            file = db.get(SourceFile, item["file_id"])
            if not file or file.status not in {"PARSED", "READY"}:
                raise KnowledgeError("PROJECT_NOT_READY", "请先完成清单内全部 PDF 的解析。", 409)
            access._confirm_source(db, file)
            view = service._default_parsed_view(db, item["revision_id"], "PDF")
            if view.status != "PARSED" or item.get("view_id", view.view_id) != view.view_id:
                raise KnowledgeError("PROJECT_SOURCE_CHANGED", "解析版本已变化，请重新选择。", 409)
            selected.append(dict(item, view_id=view.view_id))
        scope = tuple((s["file_id"], s["revision_id"], s["view_id"]) for s in selected)
        authorized(db, actor, scope)
    return _batch_outcome(service, selected, receipt.get("generation_intent")), scope


def _batch_outcome(service, selected, generation_intent=None):
    with Session(service.engine) as db:
        existing = batch_notes(db, selected)
    offered, skipped = [], []
    for source in selected:
        item = dict(source)
        if generation_intent:
            item["generation_intent"] = generation_intent
        if note := existing.get(item["file_id"]):
            binding = ("旧版原文或旧解析" if not note.current else
                       "同版整篇范围" if note.full_range else "同版局部范围")
            item["prior_note"] = f"{binding}的正式笔记 v{note.version}"
            if note.blocks(generation_intent):
                skipped.append(f"{item['relative_path'].split('/')[-1]}（已有{item['prior_note']}）")
                continue
        offered.append(item)
    message = ""
    if skipped:
        message += f"跳过 {len(skipped)} 份：" + "、".join(skipped) + "。"
    if not offered:
        message += "无需重复生成。"
    elif len(offered) == 1:
        name = offered[0]["relative_path"].split("/")[-1]
        message += f"将为 {name} 生成笔记。"
        if offered[0].get("prior_note"):
            message += "原稿会保留。"
    else:
        message += f"有 {len(offered)} 份待生成，确认前可调整清单。"
    return dict(status="task_status", project_message=message, batch_sources=offered)


def batch_after_project(service, actor, turn_id, project_id, run_id):
    """Resume only from this turn's completed project run. Never opt in later additions."""
    from .projects import get_run, requests
    from .workbench_discovery import Scope

    if not actor.is_owner:
        raise KnowledgeError("OWNER_REQUIRED", "项目对话仅本人可用。", 403)
    project = get_project(service, project_id)
    with service.engine.connect() as db:
        origin = db.scalar(select(requests.c.run_id).where(requests.c.request_id == f"chat-{turn_id}"))
    if origin != str(run_id):
        raise KnowledgeError("PROJECT_SCOPE", "请从本次项目准备的原对话继续。", 409)
    run = get_run(service, project_id, run_id)
    if run["state"] != "completed" or run["action"] not in {"prepare", "resume"}:
        raise KnowledgeError("PROJECT_NOT_READY", "项目准备尚未完成，请先查看并处理原任务。", 409)

    expected = {(row["file_id"], row["revision_id"], row["view_id"]) for row in run["items"]
                if row["path"].lower().endswith(".pdf")}
    selector = Scope(kind="folder", folder=project["prefix"]).checked_actor(actor)
    scope, pending = generation_scopes(service, selector, file_ids=[ref[0] for ref in expected])
    if pending or set(scope) != expected:
        raise KnowledgeError("PROJECT_SOURCE_CHANGED", "原件或解析版本已变化，请重新盘点。", 409)
    with Session(service.engine) as db:
        authorized(db, actor, scope)
    choices = _pdf_choices(service, project["prefix"], scope)
    if len(choices) != len(expected):
        raise KnowledgeError("PROJECT_SOURCE_CHANGED", "原件或解析版本已变化，请重新盘点。", 409)
    outcome = _batch_outcome(service, choices)
    outcome["project_run"] = dict(id=run["id"], project_id=project["id"])
    return outcome, scope


def _pdf_choices(service, prefix, scope):
    with Session(service.engine) as db:
        check_project_scope(db, prefix, scope)
        files = {f.file_id: f for f in db.scalars(select(SourceFile).where(
            SourceFile.file_id.in_([s[0] for s in scope]), SourceFile.kind == "PDF"))}
        return [dict(file_id=k, revision_id=rev, view_id=v, relative_path=files[k].relative_path,
                     kind="PDF") for k, rev, v in scope if k in files and files[k].observed_revision_id == rev]


def project_threads(service, actor, project_id):
    if not actor.is_owner:
        raise KnowledgeError("OWNER_REQUIRED", "项目对话仅本人可见。", 403)
    if project_id is not None:
        get_project(service, project_id)
    with service.engine.connect() as db:
        # A continuation is often just “继续”. Name by the original request
        # while keeping recently resumed conversations at the top.
        first = func.first_value(turns.c.question).over(
            partition_by=turns.c.thread_id, order_by=(turns.c.created_at, turns.c.turn_id))
        recent = select(turns.c.thread_id, first.label("question"), turns.c.created_at).join(threads).where(
            threads.c.project_id == project_id, threads.c.owner_id == owner(actor)
        ).distinct(turns.c.thread_id).order_by(turns.c.thread_id, turns.c.created_at.desc()).subquery()
        return [dict(thread_id=row.thread_id, title=row.question[:80], updated_at=row.created_at.isoformat())
                for row in db.execute(select(recent).order_by(recent.c.created_at.desc()).limit(80))]


def check_project_scope(db, prefix, scope, edit=None):
    ids = {s[0] for s in scope}
    if ids:
        found = set(db.scalars(select(SourceFile.file_id).where(
            SourceFile.file_id.in_(ids), SourceFile.withdrawn_at.is_(None),
            SourceFile.path_key.startswith(prefix.casefold() + "/", autoescape=True))))
        if found != ids:
            raise KnowledgeError("PROJECT_SCOPE", "选择的原件不在当前项目内。", 409)
    if edit and db.scalar(select(Note.source_file_id).where(Note.note_id == edit.note_id)) not in ids:
        raise KnowledgeError("PROJECT_SCOPE", "请选择项目内笔记。", 409)


def project_scope(service, actor, body, scope):
    if not actor.is_owner:
        raise KnowledgeError("OWNER_REQUIRED", "项目对话仅本人可用。", 403)
    project = get_project(service, body.project_id)
    prefix = project["prefix"]
    # A missing selection means the project, never the library or the global inbox.
    for folder in (body.current_folder, body.browse_scope.folder if body.browse_scope else None):
        if folder and (folder.casefold() != prefix.casefold() and not within(folder, prefix)
                       or any(part in ("", ".", "..") for part in folder.split("/")) or "\\" in folder):
            raise KnowledgeError("PROJECT_SCOPE", "文件夹不在当前项目内。", 409)
    with service.engine.connect() as db:
        check_project_scope(db, prefix, scope, body.edit_target)
    return project


def confirm_project(app, actor, turn_id, proposal):
    """Execute the server's original proposal after owner confirmation and a fresh cloud check."""
    from .projects import get_run, start_run

    if not actor.is_owner:
        raise KnowledgeError("OWNER_REQUIRED", "仅本人可以确认项目任务。", 403)
    service = app.state.service
    project = get_project(service, proposal["project_id"])
    action, run_id = proposal["action"], proposal["run_id"]
    organize = proposal["organize"]
    if action == "resume" and get_run(service, project["id"], run_id)["organize"] != organize:
        raise KnowledgeError("PROJECT_SCOPE", "原任务的整理范围已变化，请核对后再试。", 409)
    if organize and not project["allow_moves"]:
        raise KnowledgeError("PROJECT_MOVES_DISABLED", "项目未允许移动原件。", 403)
    if organize and action == "prepare" and (
            "plan_id" not in proposal or proposal["plan_id"] not in (None, turn_id)):
        raise KnowledgeError("PROJECT_PLAN_INVALID", "这份整理确认未绑定有效方案，请重新查看建议。", 409)
    run = start_run(app, project["id"], request_id="chat-" + turn_id, action=action, run_id=run_id,
                    allow_cloud=proposal["allow_cloud"], organize=organize, plan_id=proposal.get("plan_id"))
    result = dict(status="task_status", project_message="请查看项目任务的实时明细。",
                  project_run={"id": run["id"], "project_id": project["id"]})
    if proposal["then_batch"]:
        result.update(after_project="batch", project_message="项目准备完成后可核对缺少正式笔记的 PDF，确认前不会提交生成。")
    return result


class ProjectTurn:
    def __init__(self, app, project, intent, question):
        self.app = app
        self.batch_refs = None
        self.recent_note = None
        self.prepare_refs = ()
        self.scope_notice = ""
        self.project = project
        self.intent = intent
        self.question = question
        self.then_batch = False
        self.tool = {"batch": "prepare_generation", "status": "get_task_status", "notes_status": "get_task_status",
                     "change_project_files": "change_project_files"}.get(intent, "prepare_project")

    def _last_run(self, r):
        from .projects import get_run
        with r.service.engine.connect() as db:
            run_id = db.scalar(select(turns.c.result["project_run"]["id"].astext).join(threads).where(
                threads.c.project_id == self.project["id"], turns.c.thread_id == r.thread_id,
                threads.c.owner_id == owner(r.actor), turns.c.owner_id == owner(r.actor),
                turns.c.result["project_run"]["id"].astext.is_not(None),
                turns.c.status == "task_status").order_by(turns.c.created_at.desc()).limit(1))
        return get_run(r.service, self.project["id"], run_id) if run_id else None

    def _last_suggestion(self, r):
        from .projects import requests

        # Include the old action receipt so a pre-upgrade, text-only suggestion
        # shadows earlier plans. A durable project request consumes it even if
        # the outer chat receipt was lost. Never infer destinations from text.
        if not getattr(r, "followup", False):
            return None
        with r.service.engine.connect() as db:
            suggestion = turns.c.result["project_suggestion"]
            legacy = turns.c.result["trace"]["decisions"].contains([{"action": "prepare_project", "mode": "suggest"}])
            applied = requests.c.body["plan_id"].astext == turns.c.turn_id
            return db.execute(select(turns.c.turn_id, suggestion.label("snapshot"), applied.label("applied"))
                              .join(threads, threads.c.thread_id == turns.c.thread_id)
                              .outerjoin(requests, requests.c.request_id == "chat-" + turns.c.turn_id).where(
                threads.c.project_id == self.project["id"], turns.c.thread_id == r.thread_id,
                threads.c.owner_id == owner(r.actor), turns.c.owner_id == owner(r.actor),
                turns.c.status == "task_status", suggestion.is_not(None) | legacy | applied
            ).order_by(turns.c.created_at.desc(), turns.c.turn_id.desc()).limit(1)).first()

    def context(self, runtime):
        self.recent_note = None
        info = {"scope_notice": self.scope_notice} if self.scope_notice else {}
        if runtime.actor.is_owner and self.prepare_refs:
            with runtime.service.engine.connect() as db:
                check_preparation_sources(db, self.project["prefix"], self.prepare_refs)
            names = [s["relative_path"].split("/")[-1] for s in self.prepare_refs]
            info["unparsed_pdfs"] = names if sum(len(n.encode()) + 4 for n in names) <= 6000 else len(names)
        if not runtime.actor.is_owner or not runtime.followup:
            return info
        runtime.guard()
        run = self._last_run(runtime) if self.intent == "root" else None
        if run:
            info["last_project_task"] = {key: run[key] for key in ("action", "state", "stage", "organize")}
        if self.intent == "root" and (prior := self._last_suggestion(runtime)):
            info["project_suggestion_applied" if prior.applied else "project_suggestion"] = True
        # Project turns are not QA history. Expose only whether a still-visible
        # selection can be refined, not old paths, contents or authority.
        # Decide uses the project's readable list, which can include Markdown.
        # The generation selector computes its own numbers over eligible PDFs.
        refs = runtime.scope
        if refs:
            with runtime.service.engine.connect() as db:
                batch = self._previous_batch(db, runtime)
                previous = self._selection(batch, refs)
                # A single accepted job is an unambiguous conversation reference.
                # Keep identifiers server-side. A newer, unfinished batch shadows old receipts.
                if (len(previous) == 1 and previous[0] and runtime.notes and not runtime.reading_note):
                    from .workbench_agent_batch import batch_receipts
                    from .workbench_chat_edit import Target
                    _, saved, _ = batch_receipts(db, batch[0], batch[1])
                    if len(saved) == 1:
                        ref = refs[previous[0]-1]
                        note_id = saved[0]["note_id"]
                        head = db.scalar(select(Note.current_revision_id).where(
                            Note.note_id == note_id, Note.source_file_id == ref[0]))
                        if head:
                            self.recent_note = ref, Target(note_id=note_id, revision_id=head)
            if self.recent_note:
                ref, target = self.recent_note
                try:
                    outline = runtime.reading_outline(ref, target)
                except KnowledgeError:
                    # An optional reference must not block independent questions.
                    self.recent_note = None
                else:
                    info["recent_note"] = dict(document=previous[0], **outline)
            if any(previous):
                info["previous_selection"] = previous
        return info

    @staticmethod
    def _previous_batch(db, runtime):
        return db.execute(select(turns.c.turn_id, turns.c.result["batch_sources"]).where(
            turns.c.thread_id == runtime.thread_id, turns.c.owner_id == owner(runtime.actor),
            turns.c.status == "task_status", turns.c.result["batch_sources"].is_not(None)
        ).order_by(turns.c.created_at.desc(), turns.c.turn_id.desc()).limit(1)).first()

    @staticmethod
    def _selection(batch, refs):
        prior = batch[1] if batch else []
        numbers = {tuple(ref): i for i, ref in enumerate(refs, 1)}
        return [numbers.get((x["file_id"], x["revision_id"], x["view_id"])) for x in prior]

    def _readiness(self, r):
        from .project_preparation import index_label, project_indexes
        prefix = self.project["prefix"]
        indexed = project_indexes(r.service, r.actor, prefix)
        paths = [f["relative_path"] for f in r.service.list_files(actor=r.actor, prefix=prefix)]
        if not paths:
            return "项目里还没有登记的资料，暂时查不到关联笔记。刚放进文件的话，可以在「资料准备」里同步目录。"
        return "\n".join(["项目内已登记资料的当前索引状态：", *(
            f"{path.removeprefix(prefix + '/')} · {index_label(*indexed.get(path, (0, 0)))}" for path in paths)])

    def selected(self, runtime, step):
        """Dispatch the agent's choice. The server supplies scope and checks effects."""
        if self.intent not in {"root", "subset"}:  # already bound checkpoint
            return self.invoke(runtime)
        action, mode = step["action"], step.get("mode")
        if action == "prepare_generation":
            generation_intent = step.get("generation_intent")
            if focus := step.get("focus"):
                # Search and generation snapshots can differ. Bind to exact revisions,
                # never reuse a number as an index in the generation list.
                refs = [runtime.scope[i - 1] for i in focus]
                if not all(ref in (self.batch_refs or ()) for ref in refs):
                    return self.message("所指资料暂不可生成笔记，请核对 PDF 和解析版本。")
                from .workbench_chat_edit import check_current_source
                check_current_source(runtime.service, runtime.actor, refs)
                choices = _pdf_choices(runtime.service, self.project["prefix"], refs)
                if len(choices) != len(refs):
                    return self.message("未能核对全部目标文件，请重新确认。")
                return {"outcome": _batch_outcome(runtime.service, choices, generation_intent)}
            return self.batch(runtime, generation_intent)
        if self.intent != "root":
            raise KnowledgeError("PROJECT_SCOPE", "请先回到项目根目录。", 409)
        if action == "prepare_project":
            if mode == "suggest":
                from .project_preparation import suggest_project
                runtime.guard()
                snapshot = {}
                message = suggest_project(runtime, self.project["prefix"], self.question, snapshot=snapshot)
                return self.message(message, project_suggestion=snapshot)
            intent = "prepare" if mode in {"index", "organize"} else mode
        elif action == "get_task_status":
            intent = "notes_status" if mode == "batch" else "status"
        else:
            intent = "change_project_files"
        command = ProjectTurn(self.app, self.project, intent, self.question)
        command.then_batch = step.get("then") == "batch"
        return command.invoke(runtime, requested_mode=mode)

    def invoke(self, runtime, *, requested_mode=None):
        from .projects import start_run, get_run
        r = runtime
        r.guard()
        pid = self.project["id"]
        if self.intent == "change_project_files":
            return self.message("请在当前项目的文件管理中选择待导入的文件或待移出的原件，核对具体对象后再执行。", manage_project_files=True)
        if self.intent == "batch":
            return self.batch(r)
        if self.intent == "notes_status":
            return self.notes_status(r)
        run_id = None
        if self.intent in {"status", "resume"}:
            run = self._last_run(r)
            if self.intent == "status" and requested_mode == "project":
                ref = {"project_run": {"id": run["id"], "project_id": pid}} if run else {}
                note = "已采纳上次建议，请查看原任务逐项结果。\n" if run and run.get("adopted_plan") else ""
                return self.message(note + self._readiness(r), **ref)
            if not run:
                return self.message("这个对话没有可接续的项目任务。请回到原对话或查看项目任务记录。")
            run_id = run["id"]
            if self.intent == "status":
                return self.message("请查看项目任务的实时明细。", project_run={"id": run_id, "project_id": pid})
        if requested_mode in {"index", "organize", "resume"}:
            organize = run["organize"] if self.intent == "resume" else requested_mode == "organize"
            if organize and not self.project["allow_moves"]:
                return self.message("项目未允许移动原件。请在「资料准备」开启整理权限，或只要求建立索引。")
            proposal = dict(project_id=pid, action=self.intent, run_id=run_id, organize=organize,
                            allow_cloud=r.allow_cloud, then_batch=self.then_batch and r.allow_cloud)
            if requested_mode == "organize":
                proposal["plan_id"] = None
                if prior := self._last_suggestion(r):
                    if prior.applied:
                        return self.message("上次建议已提交，可查看原任务核对进度。\n"
                                            "待确认新任务：将重新判断整个项目（包含新增资料），"
                                            "移动归属明确的原件并建立索引。确认前不会启动。", project_proposal=proposal)
                    return self._adopt(r, proposal, prior.turn_id, prior.snapshot)
            verb = "继续上次未完成的任务" if run_id else "准备整个项目"
            effect = "按内容分类并移动归属明确的原件，建立索引" if organize else "保留原件位置，建立索引"
            return self.message(f"待确认：{verb}，{effect}。确认前不会启动任务。", project_proposal=proposal)
        # Only inventory is safe without an owner-confirmed proposal, including on replay.
        if self.intent != "preview":
            return self.message("请重新确认这次要对项目执行的操作。")
        run = start_run(self.app, pid, request_id="chat-" + r.turn_id, action="preview",
                        run_id=None, allow_cloud=False, organize=False)
        message = self._readiness(r) if requested_mode == "preview" else "请查看项目任务的实时明细。"
        return self.message(message, project_run={"id": run["id"], "project_id": pid})

    def _adopt(self, runtime, proposal, origin, suggestion):
        from .workbench_organization import adopt_project_suggestion

        if not suggestion or not suggestion.get("items"):
            return self.message("上次建议没有可核对的原件版本和分类记录。请先准备资料，再重新查看分类建议。")
        refs = {(i["file_id"], i["revision_id"], i["view_id"]) for i in suggestion["items"]}
        if not refs.issubset(set(map(tuple, runtime.scope))):
            return self.message("建议中的原件、修订或可读范围已变化，未启动整理。请重新查看分类建议。")
        try:
            plan = adopt_project_suggestion(runtime.service, self.project, runtime.turn_id, origin, suggestion)
        except KnowledgeError as exc:
            return self.message(f"未采用上次建议。{exc.message} 请重新查看分类建议。")
        prefix = self.project["prefix"] + "/"
        proposal["plan_id"] = plan["plan_id"]
        lines = [f"待确认：仅按上次建议整理并建立索引，共 {len(refs)} 份。新增资料不在本次范围内。"]
        for item in plan["items"]:
            target = item["to_path"].removeprefix(prefix) if item["status"] == "ready" else "保留原位"
            lines.append(f"{item['from_path'].removeprefix(prefix)} → {target}。{item['reason']}")
        return self.message("\n".join(lines), project_proposal=proposal)

    def message(self, message, **values):
        return {"outcome": {"status": "task_status", "project_message": message, **values}}

    def notes_status(self, r):
        with r.service.engine.connect() as db:
            batch = self._previous_batch(db, r)
            if not batch or not batch[1]:
                return self.message("当前对话没有批量笔记记录。")
            turn_id, refs = batch
            check_project_scope(db, self.project["prefix"], [(x["file_id"],) for x in refs])
            messages, saved = [], []
            for ref in refs:
                key = f"batch:{turn_id}:{ref['file_id']}"
                job = db.execute(select(GenerationJob.state, GenerationJob.result, GenerationJob.input)
                                 .where(GenerationJob.idempotency_key == key)).first()
                label = "待确认提交"
                if job and all(job.input.get(k) == ref[k] for k in ("file_id", "revision_id", "view_id")):
                    label = {"QUEUED": "排队中", "RUNNING": "生成中", "FAILED": "失败",
                             "CANCELLED": "已取消"}.get(job.state, "尚无正式保存回执")
                    receipt = job.result or {}
                    if job.state == "COMPLETED" and receipt.get("note_id") and receipt.get("revision_id"):
                        saved.append(dict(ref, note_id=receipt["note_id"], note_revision_id=receipt["revision_id"],
                                          title=job.input["title"]))
                        label = "已正式保存"
                messages.append(ref["relative_path"].split("/")[-1] + " " + label)
        return self.message("。".join(messages), saved_notes=saved)

    def batch(self, r, generation_intent=None):
        refs = self.batch_refs if self.batch_refs is not None else r.scope
        if not refs and not self.prepare_refs:
            return self.message("项目里还没有可以选择的 PDF，请先完成资料准备。")
        from .workbench_chat_edit import check_current_source
        if refs:
            check_current_source(r.service, r.actor, refs)
        choices = _pdf_choices(r.service, self.project["prefix"], refs) if refs else []
        if not choices and not self.prepare_refs:
            return self.message("请先选择项目里的 PDF。")
        if not r.allow_cloud or not r.model:
            return self.message("请明确勾选要生成笔记的 PDF。")
        with Session(r.service.engine) as db:
            # Resolve coverage from saved revisions, never from the selector's
            # empty result (which can equally mean an unknown document).
            if generation_intent == "missing" and choices and not self.prepare_refs:
                existing = batch_notes(db, choices)
                if all((note := existing.get(x["file_id"])) and note.blocks(generation_intent)
                       for x in choices):
                    return self.message(f"当前范围内的 {len(choices)} 份 PDF 都已有同版整篇笔记，无需重复生成。")
            labels = [dict(number=i, name=x["relative_path"].split("/")[-1],
                           title=(db.get(ParsedView, x["view_id"]).title or "")[:120])
                      for i, x in enumerate(choices, 1)]
            previous = self._selection(self._previous_batch(db, r), [(x["file_id"], x["revision_id"], x["view_id"]) for x in choices])
        for item in self.prepare_refs:
            choices.append(item)
            labels.append(dict(number=len(choices), name=item["relative_path"].split("/")[-1],
                               needs_preparation=True))
        data = dict(question=self.question, documents=labels, previous_selection=previous)

        def check():
            r.guard()
            if refs:
                check_current_source(r.service, r.actor, refs)
            with r.service.engine.connect() as db:
                check_project_scope(db, self.project["prefix"], refs)
                if self.prepare_refs:
                    check_preparation_sources(db, self.project["prefix"], self.prepare_refs)

        if hasattr(r.guard, "reserve_physical_send"):
            check.reserve_physical_send = r.guard.reserve_physical_send
        start = monotonic()
        usage = "unknown"
        try:
            result, usage = r.model.invoke("project_select", data, guard=check)
            indexes = Selection.model_validate(result).selected
        except ValidationError:
            indexes = []
        finally:
            r.observe("project_select", monotonic() - start, usage)
        if not indexes or len(set(indexes)) != len(indexes) or not all(1 <= i <= len(choices) for i in indexes):
            return self.message("未能唯一确定要生成的资料，请在项目中手选 PDF。")
        selected = [choices[i-1] for i in indexes]
        check()
        if any("view_id" not in item for item in selected):
            names = []
            for item in selected:
                self.app.state.generation._confirm_source(item["file_id"])
                name = item["relative_path"][len(self.project["prefix"]) + 1:]
                names.append(name + ("（已解析）" if "view_id" in item else "（待解析）"))
            message = (f"选中 {len(selected)} 份 PDF：" + "、".join(names) + "。"
                       "确认后将按需把 PDF 和正文片段发送至已配置的解析与向量服务，可能产生费用。"
                       "完成后可预览笔记设置，尚未提交生成。")
            return self.message(message, prepare_sources=selected, generation_intent=generation_intent)
        return {"outcome": _batch_outcome(r.service, selected, generation_intent)}
