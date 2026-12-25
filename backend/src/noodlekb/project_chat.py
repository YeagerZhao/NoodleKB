"""Bind project conversations to server-owned scopes and actual operation receipts."""
from time import monotonic

from pydantic import Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .errors import KnowledgeError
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


def batch_scope(service, selector, *, file_ids=None):
    """Generation needs a fixed parsed PDF. It must not depend on embedding progress."""
    conditions = _scope_conditions(selector)
    if file_ids is not None:
        conditions.append(SourceFile.file_id.in_(file_ids))
    with Session(service.engine) as db:
        files = db.scalars(select(SourceFile).where(
            *conditions, SourceFile.kind == "PDF", SourceFile.withdrawn_at.is_(None),
            SourceFile.observation_error.is_(None), SourceFile.status.in_(("PARSED", "READY")),
        ).order_by(SourceFile.file_id).limit(MAX_SCOPE_SNAPSHOT + 1)).all()
        if len(files) > MAX_SCOPE_SNAPSHOT:
            raise KnowledgeError("CHAT_SCOPE_TOO_LARGE", "请缩小范围后选择 PDF。", 422)
        result = []
        for file in files:
            view = service._default_parsed_view(db, file.observed_revision_id, file.kind)
            if view.status == "PARSED":
                result.append((file.file_id, file.observed_revision_id, view.view_id))
        return tuple(result)


def _batch_outcome(service, selected):
    with Session(service.engine) as db:
        existing = set(db.scalars(select(Note.source_file_id).where(
            Note.source_file_id.in_([x["file_id"] for x in selected]))))
    offered = [x for x in selected if x["file_id"] not in existing]
    message = (f"选中 {len(selected)} 份，跳过已有正式笔记的 {len(existing)} 份。"
               + ("请核对待生成的资料后提交。" if offered else "无需重复生成。"))
    if 0 < len(offered) <= 20:
        message += "待生成清单：" + "、".join(
            f"{number}. {item['relative_path'].split('/')[-1]}" for number, item in enumerate(offered, 1))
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
    scope = batch_scope(service, selector, file_ids=[ref[0] for ref in expected])
    if set(scope) != expected:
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
    run = start_run(app, project["id"], request_id="chat-" + turn_id, action=action, run_id=run_id,
                    allow_cloud=proposal["allow_cloud"], organize=organize)
    result = dict(status="task_status", project_message="请查看项目任务的实时明细。",
                  project_run={"id": run["id"], "project_id": project["id"]})
    if proposal["then_batch"]:
        result.update(after_project="batch", project_message="项目准备完成后可核对缺少正式笔记的 PDF，确认前不会提交生成。")
    return result


class ProjectTurn:
    def __init__(self, app, project, intent, question):
        self.app = app
        self.batch_refs = None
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

    def context(self, runtime):
        if not runtime.actor.is_owner or not runtime.followup:
            return {}
        runtime.guard()
        run = self._last_run(runtime) if self.intent == "root" else None
        info = {"last_project_task": {key: run[key] for key in ("action", "state", "stage", "organize")}} if run else {}
        # Project turns are not QA history. Expose only whether a still-visible
        # selection can be refined, not old paths, contents or authority.
        refs = self.batch_refs if self.batch_refs is not None else runtime.scope
        if refs:
            with runtime.service.engine.connect() as db:
                previous = self._selection(db, runtime, refs)
            if any(previous):
                info["previous_selection"] = previous
        return info

    @staticmethod
    def _selection(db, runtime, refs):
        prior = db.scalar(select(turns.c.result["batch_sources"]).where(
            turns.c.thread_id == runtime.thread_id, turns.c.owner_id == owner(runtime.actor),
            turns.c.status == "task_status", turns.c.result["batch_sources"].is_not(None)
        ).order_by(turns.c.created_at.desc()).limit(1)) or []
        numbers = {tuple(ref): i for i, ref in enumerate(refs, 1)}
        return [numbers.get((x["file_id"], x["revision_id"], x["view_id"])) for x in prior]

    def _readiness(self, r):
        from .project_preparation import index_label, project_indexes
        prefix = self.project["prefix"]
        indexed = project_indexes(r.service, r.actor, prefix)
        paths = [f["relative_path"] for f in r.service.list_files(actor=r.actor, prefix=prefix)]
        if not paths:
            return "项目内暂无已登记的资料，尚不能核实可搜索范围。"
        return "\n".join(["项目内已登记资料的当前索引状态：", *(
            f"{path.removeprefix(prefix + '/')} · {index_label(*indexed.get(path, (0, 0)))}" for path in paths)])

    def selected(self, runtime, step):
        """Dispatch the agent's choice. The server supplies scope and checks effects."""
        if self.intent not in {"root", "subset"}:  # already bound checkpoint
            return self.invoke(runtime)
        action, mode = step["action"], step.get("mode")
        if action == "prepare_generation":
            return self.batch(runtime)
        if self.intent != "root":
            raise KnowledgeError("PROJECT_SCOPE", "请先回到项目根目录。", 409)
        if action == "prepare_project":
            if mode == "suggest":
                from .project_preparation import suggest_project
                runtime.guard()
                return self.message(suggest_project(runtime, self.project["prefix"], self.question))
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
                return self.message(self._readiness(r), **ref)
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

    def message(self, message, **values):
        return {"outcome": {"status": "task_status", "project_message": message, **values}}

    def notes_status(self, r):
        with r.service.engine.connect() as db:
            batch = db.execute(select(turns.c.turn_id, turns.c.result["batch_sources"]).where(
                turns.c.thread_id == r.thread_id, turns.c.owner_id == owner(r.actor),
                turns.c.result["batch_sources"].is_not(None)).order_by(turns.c.created_at.desc()).limit(1)).first()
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

    def batch(self, r):
        refs = self.batch_refs if self.batch_refs is not None else r.scope
        if not refs:
            return self.message("项目里还没有可以选择的 PDF，请先完成资料准备。")
        from .workbench_chat_edit import check_current_source
        check_current_source(r.service, r.actor, refs)
        choices = _pdf_choices(r.service, self.project["prefix"], refs)
        if not choices:
            return self.message("请先选择项目里的 PDF。")
        if not r.allow_cloud or not r.model:
            return self.message("请明确勾选要生成笔记的 PDF。")
        with Session(r.service.engine) as db:
            existing = set(db.scalars(select(Note.source_file_id).where(
                Note.source_file_id.in_([x["file_id"] for x in choices]))))
            labels = [dict(number=i, name=x["relative_path"].split("/")[-1],
                           has_note=x["file_id"] in existing,
                           title=(db.get(ParsedView, x["view_id"]).title or "")[:120])
                      for i, x in enumerate(choices, 1)]
            previous = self._selection(db, r, [(x["file_id"], x["revision_id"], x["view_id"]) for x in choices])
        data = dict(question=self.question, documents=labels, previous_selection=previous)

        def check():
            r.guard()
            check_current_source(r.service, r.actor, refs)
            with r.service.engine.connect() as db:
                check_project_scope(db, self.project["prefix"], refs)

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
        return {"outcome": _batch_outcome(r.service, selected)}
