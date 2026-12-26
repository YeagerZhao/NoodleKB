"""Owner-only preparation of a single observed source in the local workbench."""
from contextlib import contextmanager
from threading import Lock
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .errors import KnowledgeError
from .folder_sync import sync_folder
from .indexing import index_documents
from .jobs import profile_hash
from .models import ChunkEmbedding, KnowledgeChunk, ParseJob, SourceFile
from .parsing.ingest import retry_pdf_job, set_pdf_permission
from .parsing.mineru import KNOWN_BATCH_RETRY_CODES, MINERU_PROFILE, UNSENT_RETRY_CODES
from .vector_index import index_embeddings
from .workbench_session import require_model_permission


class Prepare(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["parse", "retry", "index", "embed"]
    revision_id: str = Field(min_length=1, max_length=36)
    view_id: str | None = Field(max_length=36)


def _changed():
    return KnowledgeError("INDEX_INPUT_CHANGED", "资料或解析版本已变化，请刷新资料后重试。", 409)


def _status(app, file_id):
    service = app.state.service
    service._require_running()
    client = service.embedding_client
    generation = app.state.generation
    with Session(service.engine) as db:
        file = db.get(SourceFile, file_id)
        if not file or file.withdrawn_at or file.observation_error or not file.observed_revision_id:
            raise _changed()
        revision = file.observed_revision_id
        pdf = file.kind == "PDF"
        job = db.scalar(select(ParseJob).where(
            ParseJob.revision_id == revision, ParseJob.parse_profile_hash == profile_hash(MINERU_PROFILE)
        )) if pdf else None
        parse = None
        if job:
            retryable = job.status == "FAILED" and (
                (job.error_code in KNOWN_BATCH_RETRY_CODES and bool(job.remote_batch_id))
                or (job.error_code in UNSENT_RETRY_CODES and not job.remote_batch_id))
            parse = dict(job_id=job.job_id, status=job.status, allowed=job.allow_cloud,
                         error=job.error_code, retryable=retryable)
        view = None
        if file.status in {"READY", "PARSED"}:
            parsed = service._default_parsed_view(db, revision, file.kind)
            if parsed.status == "PARSED":
                view = parsed.view_id
        indexed = bool(view and file.indexed_view_id == view and
                       file.indexed_profile_hash == service.index_profile.hash)
        chunks = vectors = 0
        if indexed:
            current = (KnowledgeChunk.view_id == view, KnowledgeChunk.revision_id == revision,
                       KnowledgeChunk.index_profile_hash == service.index_profile.hash)
            chunks = db.scalar(select(func.count()).select_from(KnowledgeChunk).where(*current))
            if client and file.vector_view_id == view and file.vector_profile_hash == client.config.profile_hash:
                vectors = db.scalar(select(func.count()).select_from(KnowledgeChunk).join(
                    ChunkEmbedding, ChunkEmbedding.chunk_id == KnowledgeChunk.chunk_id
                ).where(*current, ChunkEmbedding.embedding_profile_hash == client.config.profile_hash))
        return dict(revision_id=revision, view_id=view, status=file.status, indexed=indexed,
                    chunks=chunks, vectors=vectors, parse=parse, parser=app.state.pdf_parser is not None,
                    embedding=client is not None, query=service.allow_query_cloud,
                    enhanced=bool(service.translation_client and service.allow_translation_cloud and
                                  service.rerank_client and service.allow_rerank_cloud),
                    answer=bool(service.answer_client and service.allow_generation_cloud),
                    generation=bool(pdf and generation.model and service.allow_generation_cloud),
                    vision=bool(generation.vision_client and generation.allow_vision_cloud))


def install_preparation(app, require_owner):
    router = APIRouter(prefix="/v1/workbench", dependencies=[Depends(require_owner)])
    # The workbench uses a single API process. Keep concurrent tabs from sending the same input twice.
    lock = Lock()

    @contextmanager
    def writing():
        if not lock.acquire(blocking=False):
            raise KnowledgeError("PREPARATION_BUSY", "正在同步或建索引，请稍后刷新状态。", 409)
        try:
            yield
        finally:
            lock.release()

    @router.post("/sync")
    def sync():
        with writing():
            report = sync_folder(app.state.service)
        return dict(status=report["status"], success=report["success_count"], failed=report["failed_count"],
                    pending=len(report["pending_paths"]), withdrawn=len(report["withdrawn"]),
                    errors=[{"path": item["relative_path"], "code": item["code"]} for item in report["errors"][:5]])

    path = "/sources/{file_id}/preparation"

    @router.get(path)
    def status(file_id: str):
        return _status(app, file_id)

    @router.post(path)
    def prepare(request: Request, file_id: str, body: Prepare):
        if body.action != "index":
            require_model_permission(request)
        service = app.state.service
        source = (file_id, body.revision_id, body.view_id)
        with writing():
            state = _status(app, file_id)
            if (state["revision_id"], state["view_id"]) != source[1:]:
                raise _changed()
            if body.action in ("parse", "retry"):
                job = state["parse"]
                if not job or not state["parser"] or state["view_id"]:
                    raise KnowledgeError("PDF_NOT_AVAILABLE", "请检查解析配置和当前 PDF 状态。", 409)
                # Do not authorize upload of a stale snapshot after an external
                # replacement that a folder sync has not observed yet.
                app.state.generation._confirm_source(file_id)
                if body.action == "retry":
                    retry_pdf_job(service, job["job_id"], source=source)
                elif job["status"] == "QUEUED":
                    set_pdf_permission(service, job["job_id"], True, source=source)
                elif not job["allowed"]:
                    raise _changed()
            else:
                if not body.view_id:
                    raise _changed()
                if body.action == "index":
                    result = index_documents(service, source=source)
                else:
                    if not state["indexed"] or not state["chunks"]:
                        raise KnowledgeError("INDEX_REQUIRED", "请先建立包含正文的本地索引。", 409)
                    result = index_embeddings(service, allow_cloud=True, source=source)
                if result["errors"]:
                    error = result["errors"][0]
                    raise KnowledgeError(error["code"], error.get("message", "建立索引失败，请检查服务配置。"), 409)
                if not result["indexed_count"] and not result["unchanged_count"]:
                    raise _changed()
            return _status(app, file_id)

    app.include_router(router)
