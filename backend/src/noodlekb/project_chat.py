"""Bind project conversations to server-owned scopes and actual operation receipts."""
from time import monotonic
import re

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
    selected: list[int] = Field(max_length=20)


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


def allowed_project_action(text, selected_count):
    """Only user-authorized effects can enter the project menu. Never infer permission from model JSON."""
    q = re.sub(r"\s+", "", text).rstrip("。！!")
    if re.search(r"(导入|添加|加入|移出|移除|删除|恢复).{0,12}(项目|文件|资料|文档|课件|原件)|把这份.{0,8}移出", q):
        return "change_project_files"
    if re.search(r"哪几[篇份].{0,8}保存|笔记.{0,12}(进度|保存了吗|写好了吗)|生成.{0,5}(进度|怎么样了)", q):
        return "notes_status"
    # A new instruction cannot inherit permission for a broader pending plan.
    # None of the project preparation actions accepts a file subset.
    restricted = selected_count > 0 or re.search(
        r"选中|勾选|指定的|仅限|只对|只处理|只整理|部分文件|这[一两三四五六七八九十几\d]*[篇份个]资料|这[一两三四五六七八九十几\d]*份|\.pdf|\.md", q, re.I)
    if re.search(r"(继续|重试).{0,20}(上次|初始化|未完成|没完成|没处理|失败|整理|建索引)", q):
        if restricted or re.search(r"别|不(?!确定)|勿|禁止|先看|只看|只查|如何|怎么|能否|可以吗|是否|如果|停止|取消|暂缓|[?？]", q):
            return "status"
        if re.match(r"^(?:请|帮我|只|现在|直接|再)*(继续|重试)", q):
            return "resume"
        return "status"
    if re.search(r"(上次|刚才|刚刚|这个项目|初始化|整理).{0,24}(未完成|没处理|没有处理|处理好|失败|未决|进度|怎么样|状态|结果|几份|剩下)", q):
        return "status"
    if re.search(r"(盘点|初始化|整理|建.{0,6}索引|准备.{0,5}检索|同步目录|再检查一遍)", q) and not re.search(
            r"整理(?:一下|成|这份|这篇|一份|复习|学习|我的|这个)*(?:笔记|思路|大纲|要点|知识点)|整理成", q):
        if restricted:
            return None
        if re.search(r"(预览|盘点|不要动|别动|勿动|先看看|先看|先告诉|不要移动|只看|只查|别移|暂不|不要整理|不要建|不要上传|不执行|禁止|不要外发)", q):
            return "preview"
        if re.search(r"如何|怎么|能否|可否|是否|为什么|如果|除外|暂缓|取消|停止|[?？]|不要|别|不许|不能|只对", re.sub(
                r"(?:先|暂时)?(?:不要|别|不)(?:生成|写|做)(?:任何)?笔记", "", q)):
            return None
        if re.search(r"^(?:请|帮我|请你|现在|开始|确认|执行|把|给我|麻烦|直接|再|为|将|重新|先|对|按|同步|初始化|整理|建立|建好|这个项目|准备)", q):
            return "prepare"
    if (selected_count != 1 and "笔记" in q and re.search("生成|写|制作|做", q)
            and not re.search("先别|暂不|禁止|不要生成|不生成|别写|别做", q)):
        return "batch"
    return None


class ProjectTurn:
    def __init__(self, app, project, intent, question):
        self.app = app
        self.project = project
        self.intent = intent
        self.question = question
        q = re.sub(r"\s+", "", question)
        self.then_batch = bool(intent == "prepare" and re.search(r"(生成|写|制作|做).{0,8}笔记", q)
                               and not re.search(r"(不要|暂不|别|不|禁止|无需|取消)(生成|写|制作|做)", q))
        self.tool = {"batch": "prepare_generation", "status": "get_task_status", "notes_status": "get_task_status",
                     "change_project_files": "change_project_files"}.get(intent, "prepare_project")

    def invoke(self, runtime):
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
            with r.service.engine.connect() as db:
                run_id = db.scalar(select(turns.c.result["project_run"]["id"].astext).where(
                    turns.c.thread_id == r.thread_id, turns.c.owner_id == owner(r.actor),
                    turns.c.result["project_run"]["id"].astext.is_not(None),
                    turns.c.status == "task_status").order_by(turns.c.created_at.desc()).limit(1))
            if not run_id:
                return self.message("这个对话没有可接续的项目任务。请回到原对话或查看项目任务记录。")
        if self.intent == "status":
            run = get_run(r.service, pid, run_id)
        else:
            organize = r.allow_cloud and bool(re.search("整理|分类|归位|初始化", self.question))
            if self.intent == "prepare" and organize and not self.project["allow_moves"]:
                return self.message("项目未允许移动原件。请在「资料准备」开启整理权限，或只要求建立索引。")
            run = start_run(self.app, pid, request_id="chat-" + r.turn_id, action=self.intent,
                            run_id=run_id, allow_cloud=r.allow_cloud,
                            organize=organize)
        # Only persist a reference. Report and partial failures are resolved live on read.
        if self.then_batch and r.allow_cloud:
            return self.message("项目准备完成后，可核对缺少正式笔记的 PDF。确认前不会提交生成。",
                                project_run={"id": run["id"], "project_id": pid}, after_project="batch")
        return self.message("请查看项目任务的实时明细。", project_run={"id": run["id"], "project_id": pid})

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
        if not r.scope:
            return self.message("项目里还没有可以选择的 PDF，请先完成资料准备。")
        choices = _pdf_choices(r.service, self.project["prefix"], r.scope)
        if not choices:
            return self.message("请先选择项目里的 PDF。")
        if not r.browse and not re.search("只给|仅给|其中的|只为|只做", self.question):
            selected = choices
        elif r.allow_cloud and r.model:
            with Session(r.service.engine) as db:
                labels = [dict(number=i+1, name=x["relative_path"].split("/")[-1],
                               title=(db.get(ParsedView, x["view_id"]).title or "")[:120])
                          for i, x in enumerate(choices)]
            start = monotonic()
            result, usage = r.model.invoke("project_select", {"question": self.question, "documents": labels}, guard=r.guard)
            r.observe("project_select", monotonic()-start, usage)
            try:
                indexes = Selection.model_validate(result).selected
            except ValidationError:
                indexes = []
            if not indexes or len(set(indexes)) != len(indexes) or not all(1 <= i <= len(choices) for i in indexes):
                return self.message("未能唯一确定要生成的资料，请在项目中手选 PDF。")
            selected = [choices[i-1] for i in indexes]
        else:
            return self.message("请明确勾选要生成笔记的 PDF。")
        r.guard()
        return {"outcome": _batch_outcome(r.service, selected)}
