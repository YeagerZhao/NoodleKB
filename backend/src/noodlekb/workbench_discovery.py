"""Workbench search/QA adapter; use the same retrieval and fixed evidence checks."""
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy import select
from sqlalchemy.orm import Session

from .access import Actor
from .errors import KnowledgeError
from .workbench_session import require_model_permission
from .generation_models import GenerationJob
from .generation_diagnostics import outcome_projection
from .generation_timing import public_elapsed_seconds, public_timing
from .note_operations import now
from .indexing import normalize_prefix
from .models import SourceFile
from .note_search import find_notes
from .qa_api import answer_stream
from .retrieval import check_retrieval_scope
from .workbench_reading import HEADERS


class Scope(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["source", "folder", "all"]
    file_id: str | None = Field(default=None, min_length=1, max_length=36)
    revision_id: str | None = Field(default=None, min_length=1, max_length=36)
    view_id: str | None = Field(default=None, min_length=1, max_length=36)
    folder: str | None = Field(default=None, min_length=1,max_length=4096)

    def checked_actor(self, actor):
        ids = self.file_id, self.revision_id, self.view_id
        if self.kind == "source" and all(ids) and self.folder is None:
            return Actor(actor.client_id, fixed_retrieval=ids)
        if not any(ids):
            if self.kind == "all" and self.folder is None:
                return actor
            if self.kind == "folder" and (path := normalize_prefix(self.folder)):
                return Actor(actor.client_id, folder_retrieval=path)
        raise KnowledgeError("WORKBENCH_SCOPE_INVALID", "请选择明确的原文版本、文件夹或全库范围。", 422)


class Search(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope: Scope
    query: str = Field(min_length=1,max_length=512)
    tier: Literal["local", "fast", "enhanced"] = "local"
    target: Literal["sources", "notes"] = "sources"
    allow_query_cloud: StrictBool = False
    allow_rerank_cloud: StrictBool = False

    def options(self, actor):
        if self.tier != "local" and not actor.is_owner:
            raise KnowledgeError("OWNER_REQUIRED", "外发检索只对本人开放；只读会话可使用本地词法检索。", 403)
        cloud = self.tier != "local"
        return dict(query=self.query, mode=None if cloud else "lexical",
                    preset=self.tier if cloud else None,
                    allow_query_cloud=cloud and self.allow_query_cloud,
                    allow_rerank_cloud=self.tier == "enhanced" and self.allow_rerank_cloud, top_k=5)


class Ask(Search):
    allow_generation_cloud: StrictBool = False


def _note_titles(service, actor, query):
    return find_notes(service, actor, query)


def install_workbench_discovery(app, require_actor):
    router=APIRouter(prefix="/v1/workbench")

    @router.get("/generation-history")
    def generation_history(actor: Annotated[Actor, Depends(require_actor)], project_id: str | None = None,
                           offset: int = Query(0, ge=0), limit: int = Query(12, ge=1, le=50)):
        from .generation_book_runner import BOOK_PARENT, book_progress
        if not actor.is_owner:
            raise KnowledgeError("OWNER_REQUIRED", "生成任务记录只对本人开放。", 403)
        service = app.state.service
        service._require_running()
        ids = ("file_id", "revision_id", "view_id")
        filters = []
        if project_id is not None:
            from .project_scope import get_project
            prefix = get_project(service, project_id)["prefix"]
            filters = [SourceFile.withdrawn_at.is_(None),
                       SourceFile.path_key.startswith(prefix.casefold() + "/", autoescape=True)]
        with Session(service.engine) as session:
            rows = session.execute(select(GenerationJob.job_id,GenerationJob.input,
                GenerationJob.progress,GenerationJob.result,GenerationJob.state,GenerationJob.created_at,GenerationJob.updated_at,
                SourceFile.relative_path.label("source_path")).select_from(GenerationJob)
                .outerjoin(SourceFile,SourceFile.file_id==GenerationJob.input["file_id"].as_string())
                .where(*filters, GenerationJob.input["parent_job_id"].as_string().is_(None),
                       GenerationJob.input["kind"].as_string().is_(None) |
                       GenerationJob.input["kind"].as_string().in_(("lecture-v1", BOOK_PARENT)))
                .order_by(GenerationJob.updated_at.desc(),GenerationJob.job_id).offset(offset).limit(limit)).mappings()
            data=[]
            for row in rows:
                inputs=row["input"]
                if not all(inputs.get(key) for key in ids):
                    continue
                result=row["result"] or {}
                data.append({"job_id":row["job_id"],"state":row["state"],"source":{k:inputs[k] for k in ids},
                    "label":row["source_path"] or inputs.get("title") or "原资料",
                    "timing":public_timing(row,now()),"updated_at":row["updated_at"].isoformat(),
                    "elapsed_seconds":public_elapsed_seconds(row,now()),
                    "note_id":result.get("note_id"),"revision_id":result.get("revision_id")})
                if inputs.get("kind") == BOOK_PARENT:
                    progress = book_progress(row)
                    data[-1]["book"] = {k: progress[k] for k in ("total", "saved")}
                elif row["state"] == "COMPLETED" and outcome_projection(row)["body"] == "partial":
                    data[-1]["generation_state"] = "incomplete"
            return JSONResponse(data,headers=HEADERS)

    @router.post("/search")
    def search(request: Request, body: Search, actor: Annotated[Actor, Depends(require_actor)]):
        if not body.query.strip():
            raise KnowledgeError("INVALID_QUERY", "请填写检索关键词。", 422)
        actor=body.scope.checked_actor(actor)
        service=app.state.service
        if body.target == "notes":
            return JSONResponse({"results":_note_titles(service,actor,body.query.strip())},headers=HEADERS)
        options=body.options(actor)
        if options["allow_query_cloud"] or options["allow_rerank_cloud"]:
            require_model_permission(request)
        options["allow_cloud"]=options.pop("allow_query_cloud")
        result=service.search(**options,actor=actor)
        keys=("file_id","revision_id","view_id","relative_path","title","kind","text","locator")
        return JSONResponse({"results":[{key:row[key] for key in keys} for row in result["matches"]],
                             "tier":body.tier},headers=HEADERS)

    @router.post("/ask")
    def ask(request: Request, body: Ask, actor: Annotated[Actor, Depends(require_actor)]):
        if body.allow_query_cloud or body.allow_rerank_cloud or body.allow_generation_cloud:
            require_model_permission(request)
        if not actor.is_owner:
            raise KnowledgeError("OWNER_REQUIRED", "正文外发问答仅对本人开放。", 403)
        if body.target != "sources":
            raise KnowledgeError("INVALID_FILTER", "右栏问答只以原文为证据。", 422)
        actor=body.scope.checked_actor(actor)
        service=app.state.service
        check_retrieval_scope(service,actor)

        def project(result):
            # Do not return raw tool records, full prompt evidence, or provider audit.
            keys=("citation_id","file_id","revision_id","view_id","locator")
            paths={row["file_id"]:row["relative_path"] for row in result["retrieval"]["matches"]}
            return {"claims":result["claims"],"evidence_gaps":result["evidence_gaps"],
                    "citations":[{key:row[key] for key in keys} | {"relative_path":paths.get(row["file_id"])}
                                 for row in result["citations"]]}
        return answer_stream(service,actor,body.options(actor) | {
            "allow_generation_cloud":body.allow_generation_cloud},project=project)

    app.include_router(router)
