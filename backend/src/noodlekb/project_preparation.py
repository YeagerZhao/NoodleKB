"""Project preparation reuses the owner-only ingestion, organization and G2 services."""
from pathlib import Path
from time import monotonic
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .errors import KnowledgeError
from .file_lifecycle import path_key
from .folder_sync import _discover, sync_folder
from .indexing import index_documents
from .models import ChunkEmbedding, KnowledgeChunk, SourceFile
from .organization_plan import organization_policy
from .organization_store import read_plan
from .parsing.ingest import retry_pdf_job, set_pdf_permission
from .project_scope import within
from .vector_index import index_embeddings
from .workbench_organization import Preview, _execute, _preview
from .workbench_preparation import _status


def _item(path):
    return dict(path=path, parse="pending", organization="pending", indexed=False, vectors=0, chunks=0)


def project_indexes(service, actor, prefix):
    """Count current, visible lexical and vector chunks with G2's publication filters."""
    from .retrieval import _current_conditions, _joined_query

    client = service.embedding_client
    profile = client.config.profile_hash if client else None
    vectors = func.count(ChunkEmbedding.chunk_id).filter(
        SourceFile.vector_view_id == KnowledgeChunk.view_id, SourceFile.vector_profile_hash == profile,
        ChunkEmbedding.embedding_profile_hash == profile)
    query = _joined_query(SourceFile.relative_path, func.count(KnowledgeChunk.chunk_id), vectors)
    query = query.outerjoin(ChunkEmbedding, ChunkEmbedding.chunk_id == KnowledgeChunk.chunk_id).where(
        *_current_conditions(actor, path_key(prefix), None, service.index_profile.hash)
    ).group_by(SourceFile.file_id).order_by(SourceFile.path_key)
    with service.engine.connect() as db:
        return {path: (chunks, count) for path, chunks, count in db.execute(query)}


def index_label(chunks, vectors):
    if chunks:
        return "本地可搜，向量就绪" if chunks == vectors else "本地可搜，向量未就绪"
    return "待建索引"


def _preview_paths(service, prefix, report):
    from .access import OWNER

    with service._inventory_lock:
        paths, _, unsupported = _discover(service, report["errors"], prefix)
    report["unsupported"] = unsupported
    rules = organization_policy(service)[0]
    indexed = project_indexes(service, OWNER, prefix)
    for path in paths:
        row = _item(path.as_posix())
        chunks, vectors = indexed.get(row["path"], (0, 0))
        if chunks:
            row.update(parse="parsed", indexed=True, chunks=chunks, vectors=vectors)
        destinations = {r.destination.split("/")[-1] for r in rules if r.matches(path.name)}
        if len(destinations) == 1:
            row["suggestion"] = prefix + "/" + destinations.pop()
            row["reason"] = "仅按文件名前缀建议，尚未移动。"
        else:
            row["reason"] = "未读取正文，内容归属待判断。"
        row["reason"] = index_label(chunks, vectors) + "。" + row["reason"]
        report["items"].append(row)


def suggest_project(runtime, prefix, goal, *, snapshot=None):
    """Read a fixed project scope. Never sync, enqueue work, or publish an executable plan."""
    from .organization_graph import enrich_plan
    from .organization_plan import build_plan
    from .workbench_chat_edit import check_current_source

    service = runtime.service
    report = {"items": [], "errors": []}
    _preview_paths(service, prefix, report)
    items = {row["path"]: row for row in report["items"]}
    refs = runtime.scope
    stop = ""
    if refs and runtime.allow_cloud and service.allow_generation_cloud and service.answer_client:
        check_current_source(service, runtime.actor, refs)
        plan = build_plan(service, runtime.actor, prefix=prefix, file_ids=[ref[0] for ref in refs], autonomous=True)
        current = {(i["file_id"], i["revision_id"], i["view_id"]) for i in plan["items"]}
        if (plan.get("project_prefix") != prefix or current != set(map(tuple, refs))
                or any(i["from_path"] not in items for i in plan["items"])):
            raise KnowledgeError("PROJECT_SOURCE_CHANGED", "项目内容已变化，请重新盘点。", 409)
        # Use the same title, excerpts and category checks as project preparation.
        # Do not call _preview: that stores a move plan.
        plan = enrich_plan(service, runtime.actor, plan, allow_cloud=True, goal=goal,
                           max_calls=24, timeout_seconds=120, check_permission=runtime.guard, suggest_only=True)
        trace = plan["trace"]
        for step in trace["steps"]:
            if "usage" in step:
                runtime.observe("project_" + step["tool"], step["seconds"], step["usage"])
        runtime.meter["sends"] += trace["model_sends"]
        stop = trace["stop"]
        if snapshot is not None:
            snapshot.update(plan)
        for item in plan["items"]:
            row = items[item["from_path"]]
            row["reason"] = item["reason"]
            row["suggestion"] = (item["to_path"].rsplit("/", 1)[0] if item["to_path"]
                                 and item["status"] in {"ready", "suggested"} else None)
    runtime.guard()
    lines = [f"盘点到 {len(items)} 份资料。以下仅为分类建议，未移动、解析或建立索引。"]
    for path, row in items.items():
        target = row.get("suggestion")
        destination = target.removeprefix(prefix + "/") if target else "保留原位"
        lines.append(f"{path.removeprefix(prefix + '/')} → {destination}。{row['reason']}")
    notices = []
    if report["errors"] or report["unsupported"]:
        notices.append(f"另有 {len(report['errors'])} 项未核实，{report['unsupported']} 项格式不支持。")
    if len(refs) < len(items):
        notices.append(f"其中 {len(items) - len(refs)} 份未纳入正文分类，本次不能按建议移动。"
                       "请先在「资料准备」完成解析和索引，再查看分类建议。")
    if stop:
        notices.append(stop)
    if snapshot and "items" in snapshot:
        snapshot.update(preview_notices=notices, preview_incomplete=len(refs) < len(items))
    return "\n".join(lines + notices)


def _inventory(service, prefix, report):
    inventory = sync_folder(service, prefix=prefix)
    report.update(unsupported=inventory["unsupported_file_count"], withdrawn=inventory["withdrawn"],
                  errors=inventory["errors"], items=[])
    if inventory["reconciliation"] == "deferred":
        report["errors"].append(dict(code="INVENTORY_INCOMPLETE", message="目录未完整核实，请排除阻碍再继续。"))
    for item in inventory["files"]:
        row = _item(item["relative_path"])
        row.update(file_id=item["file_id"], revision_id=item["revision_id"])
        report["items"].append(row)
    for move in inventory["moves"]:
        row = _item(move["to_path"])
        row.update(file_id=move["file_id"], revision_id=move["revision_id"], from_path=move["from_path"],
                   organization="unchanged", reason="核实到用户移动，保留原件位置。")
        report["items"].append(row)
    for path in inventory["pending_paths"]:
        report["items"].append(_item(path) | {"code": "SYNC_PENDING"})
    # An incomplete directory scan can hide a moved file. Do not infer identities
    # until it succeeds. A rejected individual file need not block its neighbours.
    report["scan_pending"] = inventory["reconciliation"] == "deferred" or bool(inventory["pending_paths"])
    for error in inventory["errors"]:
        if error.get("relative_path") and Path(error["relative_path"]).suffix.lower() in (".md", ".pdf"):
            report["items"].append(_item(error["relative_path"]) | {
                "code": error["code"], "message": error["message"]})


def _retry_rejected(service, prefix, report):
    # The original scan was complete. A resume must not pick up later additions.
    for row in report["items"]:
        if row.get("file_id"):
            continue
        path = row["path"]
        if not within(path, prefix):
            raise KnowledgeError("PROJECT_SCOPE", "资料超出本项目。", 409)
        try:
            if path.lower().endswith(".pdf"):
                item = service.sync_pdf(path, allow_cloud=False, folder_scan=True)
            else:
                item = service.sync_markdown(path, folder_scan=True)
            row.update(file_id=item["file_id"], revision_id=item["revision_id"])
        except KnowledgeError as exc:
            _error(row, exc)
        except OSError:
            row.update(code="FILE_UNREADABLE", message="无法完成该文件的同步。")


def _check_file(service, prefix, row):
    with Session(service.engine) as db:
        file = db.get(SourceFile, row["file_id"])
        if (not file or file.withdrawn_at or file.observation_error
                or file.observed_revision_id != row["revision_id"]
                or not within(file.relative_path, prefix) or file.relative_path != row["path"]):
            raise KnowledgeError("PROJECT_SOURCE_CHANGED", "资料或位置已变，请重新盘点。", 409)


def _refresh(app, prefix, row):
    _check_file(app.state.service, prefix, row)
    state = _status(app, row["file_id"])
    if state["revision_id"] != row["revision_id"] or (
            row.get("view_id") and row["view_id"] != state["view_id"]):
        raise KnowledgeError("PROJECT_SOURCE_CHANGED", "资料修订或解析视图已变化。", 409)
    if state["parse"]:
        row["parse_job_id"] = state["parse"]["job_id"]
    row.update(view_id=state["view_id"], parse="parsed" if state["view_id"] else "pending",
               indexed=bool(state["indexed"]), vectors=state["vectors"], chunks=state["chunks"])
    return state


def _error(row, exc):
    row["code"], row["message"] = exc.code, exc.message
    if exc.code in {"PROJECT_SOURCE_CHANGED", "INDEX_INPUT_CHANGED"}:
        row.update(parse="changed", indexed=False, vectors=0, chunks=0)


def _parse(app, prefix, report, save, stop):
    service = app.state.service
    save("parse")
    waiting = []
    for row in report["items"]:
        _guard(stop)
        if not row.get("file_id"):
            continue
        row.pop("code", None)
        row.pop("message", None)
        try:
            state = _refresh(app, prefix, row)
            if state["view_id"]:
                continue
            job = state["parse"]
            if not job or not state["parser"]:
                row.update(code="PARSER_UNAVAILABLE", message="请核对 PDF 解析配置及文件状态。")
                continue
            if not report["allow_cloud"]:
                row.update(code="PDF_CLOUD_NOT_ALLOWED", message="等待允许发送 PDF 进行解析。")
                continue
            source = row["file_id"], row["revision_id"], None
            if job["status"] == "QUEUED":
                set_pdf_permission(service, job["job_id"], True, source=source)
            elif job["retryable"] and report["action"] == "resume":
                retry_pdf_job(service, job["job_id"], source=source)
            elif job["status"] == "FAILED" or not job["allowed"]:
                row.update(code=job["error"] or "PDF_CLOUD_NOT_ALLOWED", message="请检查解析任务后继续。")
                continue
            waiting.append(row)
        except KnowledgeError as exc:
            _error(row, exc)
    save("parse")
    # Parsing is owned by PdfWorker. Wait only for the fixed job IDs, with no DB transaction open.
    deadline = monotonic() + 900
    while waiting:
        if stop.wait(1):
            _guard(stop)
        changed = False
        for row in waiting[:]:
            try:
                state = _refresh(app, prefix, row)
                if not state["view_id"]:
                    job = state["parse"]
                    if job and job["allowed"] and job["status"] in {"QUEUED", "RESERVING", "UPLOADING", "POLLING"}:
                        if monotonic() < deadline:
                            continue
                        row.update(code="PARSE_PENDING", message="解析仍在后台执行，稍后继续。")
                    else:
                        row.update(code=(job or {}).get("error") or "PARSE_BLOCKED", message="请检查解析状态并继续。")
            except KnowledgeError as exc:
                _error(row, exc)
            waiting.remove(row)
            changed = True
        if changed:
            save("parse")


def _guard(stop):
    if stop.is_set():
        raise KnowledgeError("PROJECT_STOPPED", "服务关闭，重新打开后可继续。", 409)


def bind_plan(service, project, plan_id, report):
    """Freeze the project run before scheduling. A resume can never widen this scope."""
    from .workbench_organization import _check_plan

    plan = read_plan(service, plan_id)
    _check_plan(service, plan, project_id=project["id"])
    if plan.get("project_prefix") != project["prefix"]:
        raise KnowledgeError("PROJECT_SCOPE", "整理计划不属于本项目。", 409)
    items = [dict(_item(item["from_path"]), file_id=item["file_id"], revision_id=item["revision_id"],
                  view_id=item["view_id"]) for item in plan["items"]]
    report.update(scanned=True, scan_pending=False, items=items, adopted_plan=plan_id, active_plan=plan_id,
                  plans=[dict(id=plan_id, suggestion_turn_id=plan["suggestion_turn_id"])])


def _finish_plan(service, prefix, report, save, stop):
    # Save the plan ID before taking the first filesystem action. Replaying it uses
    # the same plan/file idempotency keys even after a lost response or restart.
    plan = read_plan(service, report["active_plan"])
    if plan.get("project_prefix") != prefix:
        raise KnowledgeError("PROJECT_SCOPE", "计划不属于本项目。", 409)
    rows = {row.get("file_id"): row for row in report["items"]}
    for item in plan["items"]:
        _guard(stop)
        row = rows[item["file_id"]]
        if row["organization"] == "moved":
            continue
        row.update(reason=item["reason"], plan_id=plan["plan_id"], decision=item["code"])
        if item["status"] == "ready":
            try:
                with service._organization_decisions:
                    current = read_plan(service, plan["plan_id"])
                    result = _execute(service, current, [row["file_id"]], guard=lambda: _guard(stop),
                                      project_id=plan.get("project_approval"))
                entry = next(i for i in result["items"] if i["file_id"] == row["file_id"])
                receipt = entry.get("operation", {})
                if receipt.get("state") == "COMPLETED":
                    row.update(organization="moved", path=receipt["to_path"], from_path=receipt["from_path"],
                               operation_id=receipt["operation_id"])
                else:
                    code = receipt.get("error_code") or "MOVE_PENDING"
                    row.update(organization="unresolved", decision=code,
                               reason=f"未能按计划归位，请核对原件、权限和目标位置（{code}）。")
            except KnowledgeError as exc:
                row.update(organization="unresolved", reason=exc.message, decision=exc.code)
            save("organize")
        elif item["code"] in {"already_placed", "model_keep", "not_rule"}:
            row["organization"] = "unchanged"
        else:
            row["organization"] = "unresolved"
    report.pop("active_plan")
    save("organize")


def _organize(app, prefix, report, save, stop):
    service = app.state.service
    if not report["organize"]:
        for row in report["items"]:
            row["organization"] = "skipped"
        return
    pending = [row for row in report["items"] if row["parse"] == "parsed" and not row.get("code")
               and row["organization"] in {"pending", "unresolved"}]
    if not report["allow_cloud"] or not service.allow_generation_cloud or not service.answer_client:
        for row in pending:
            row.update(organization="pending", decision="CLASSIFICATION_DISABLED", reason="按内容归位需要模型配置和授权。")
        return
    save("organize")
    while pending:
        _guard(stop)
        batch, pending = pending[:16], pending[16:]
        selected = [(i["file_id"], i["revision_id"], i["view_id"]) for i in batch]
        preview = Preview(request_id=uuid4(), prefix=prefix, intelligent=True)
        try:
            plan = _preview(service, preview, lambda: _guard(stop), goal="按内容整理，归属不明确的保留原位。",
                            selected=selected)
        except KnowledgeError as exc:
            report["errors"].append(dict(code=exc.code, message=exc.message))
            break
        report["active_plan"] = plan["plan_id"]
        report.setdefault("plans", []).append(dict(id=plan["plan_id"], trace=plan.get("trace", {})))
        save("organize")
        _finish_plan(service, prefix, report, save, stop)
        if plan.get("trace", {}).get("stop"):
            break
        unprocessed = [r for r in batch if r.get("decision") == "pending_classification"]
        if len(unprocessed) == len(batch):
            break
        pending = unprocessed + pending


def _index(app, prefix, report, save, stop):
    service = app.state.service
    save("index")
    for row in report["items"]:
        _guard(stop)
        if row.get("code") or row["parse"] != "parsed":
            continue
        try:
            _refresh(app, prefix, row)
            source = row["file_id"], row["revision_id"], row["view_id"]
            if not row["indexed"]:
                result = index_documents(service, prefix=prefix, source=source)
                if result["errors"]:
                    error = result["errors"][0]
                    raise KnowledgeError(error["code"], error["message"], 409)
                _refresh(app, prefix, row)
            if not row["indexed"] or not row["chunks"]:
                raise KnowledgeError("NO_CHUNKS", "没有可检索的正文切片。", 409)
            if row["vectors"] != row["chunks"]:
                if not report["allow_cloud"]:
                    raise KnowledgeError("EMBEDDING_NOT_AUTHORIZED", "本地已就绪，等待允许向量化。", 403)
                result = index_embeddings(service, prefix=prefix, source=source, allow_cloud=True)
                row["embedding_calls"] = len(result["calls"])
                row["embedding_usage"] = result["known_usage"] if result["usage_complete"] else "unknown"
                if result["errors"]:
                    raise KnowledgeError(result["errors"][0]["code"], "向量建立失败，请核对配置与状态。", 409)
                _refresh(app, prefix, row)
                if row["vectors"] != row["chunks"]:
                    raise KnowledgeError("INDEX_INPUT_CHANGED", "存在尚未就绪的向量。", 409)
        except KnowledgeError as exc:
            _error(row, exc)
        save("index")


def _reuse_placements(service, project_id, report):
    from .projects import runs
    # Preserve prior accepted locations only for exactly the same identities.
    with service.engine.connect() as db:
        previous = db.scalar(select(runs.c.report).where(
            runs.c.project_id == project_id, runs.c.state.in_(("completed", "partial")),
            runs.c.report["action"].astext != "preview", runs.c.report["organize"].astext == "true",
            runs.c.report["scan_pending"].astext == "false",
        ).order_by(runs.c.started_at.desc()).limit(1))
    if previous:
        stable = {(r.get("file_id"), r.get("revision_id"), path_key(r["path"]))
                  for r in previous["items"] if r["organization"] in {"moved", "unchanged"}}
        for row in report["items"]:
            if (row.get("file_id"), row.get("revision_id"), path_key(row["path"])) in stable:
                row.update(organization="unchanged", reason="版本和位置均未变化，沿用已核对的归属。")


def prepare(app, project, report, save, stop):
    service, prefix = app.state.service, project["prefix"]
    _guard(stop)
    if report["action"] == "preview":
        _preview_paths(service, prefix, report)
        return
    if report.get("active_plan"):
        _finish_plan(service, prefix, report, save, stop)
    if not report.get("scanned") or report.get("scan_pending"):
        save("scan")
        _inventory(service, prefix, report)
        report["scanned"] = True
        if report["scan_pending"]:
            return
        if report["organize"]:
            _reuse_placements(service, project["id"], report)
        save("scan")
    elif report["action"] == "resume":
        _retry_rejected(service, prefix, report)
    _parse(app, prefix, report, save, stop)
    # Unresolved items in an accepted suggestion stay put, even on resume.
    if not report.get("adopted_plan"):
        _organize(app, prefix, report, save, stop)
    _index(app, prefix, report, save, stop)
