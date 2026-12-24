"""Owner-only asynchronous note generation; existing MCP contract is unchanged."""
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from .access import Actor
from .errors import KnowledgeError
from .workbench_session import COOKIE, require_model_permission
from .workbench_chat_store import ChatStore, CHAT_GENERATION_PREFIX
from .generation_document_plan import service_document_output_preview
from .generation_diagnostics import outcome_projection
from .generation_book_runner import BOOK_PARENT, book_progress, submit_book
from .generation_material import read_pdf_material
from .generation_timing import public_elapsed_seconds, public_timing
from .note_operations import now
from .note_contracts import require_owner as require_owner_actor
from .note_files import normalize_note_path
from .workbench_chat_evidence import MAX_SCOPE_SNAPSHOT


class PreviewPdfRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_file_id: str = Field(min_length=1, max_length=36)
    document_kind: Literal["auto", "lecture", "paper", "book"] = "auto"


class GenerateNoteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    chat_turn_id: UUID | None = None
    allow_text_cloud: StrictBool = False
    source_file_id: str = Field(min_length=1, max_length=36)
    relative_path: str = Field(min_length=1, max_length=4096)
    idempotency_key: str = Field(min_length=1, max_length=128)
    document_kind: Literal["auto", "lecture", "paper"] | None = None
    preview_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    allow_visual_cloud: StrictBool = False
    verification_pages: list[StrictInt] | None = Field(default=None, max_length=32)
    atomic_concurrency: StrictInt | None = Field(default=None, ge=1, le=16)
    delivery_policy: Literal["graceful-closeout-v1"] | None = None


class BatchPdf(BaseModel):
    model_config = ConfigDict(extra="forbid")
    file_id: UUID
    revision_id: UUID
    view_id: UUID
    relative_path: str = Field(min_length=1, max_length=4096)
    document_kind: Literal["auto", "lecture", "paper"]
    preview_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class GenerateBatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # Both project selection and chat use the same per-source keys as the single-job lookup.
    turn: str = Field(pattern=r"^(?:manual:[0-9a-f-]{36}:)?[0-9a-f-]{36}$")
    items: list[BatchPdf] = Field(min_length=1, max_length=MAX_SCOPE_SNAPSHOT)
    allow_text_cloud: StrictBool = False
    allow_visual_cloud: StrictBool = False


class BookOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=200)
    start_page: StrictInt
    end_page: StrictInt


class BookExclusion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(min_length=1, max_length=300)
    start_page: StrictInt
    end_page: StrictInt


class GenerateBookRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_file_id: str = Field(min_length=1, max_length=36)
    output_dir: str = Field(min_length=1, max_length=4000)
    idempotency_key: str = Field(min_length=1, max_length=128)
    preview_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    outputs: list[BookOutput] = Field(min_length=2, max_length=128)
    exclusions: list[BookExclusion] = Field(max_length=128)
    allow_visual_cloud: StrictBool = False


class FigureVerdict(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1,max_length=128)
    accepted: StrictBool
    reason: str = Field(default="",max_length=160)


class FigureAudit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    prepared_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    review_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    verdicts: list[FigureVerdict] = Field(max_length=256)


class FigurePlacement(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1,max_length=128)
    page: StrictInt = Field(ge=1)
    required: StrictBool = True
    anchor_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    anchor_index: StrictInt | None = Field(default=None,ge=0)
    alt: str = Field(min_length=1,max_length=240)
    visual_id: str | None = Field(default=None,pattern=r"^[A-Za-z0-9_-]{1,64}$")
    logical_table_id: str | None = Field(default=None,pattern=r"^[A-Za-z0-9_-]{1,64}$")
    box: list[float] | None = Field(default=None,min_length=4,max_length=4)


class ReconcileFigures(BaseModel):
    model_config = ConfigDict(extra="forbid")
    review_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    figures: list[FigurePlacement] = Field(max_length=128)
    inventory_complete: StrictBool = False


def public_job(job, *, jobs=None):
    # Private Atom text and prompts are not a task-list response.
    visible = {k: job[k] for k in ("job_id", "state", "result", "error_code")}
    current = job
    if job["input"].get("kind") == BOOK_PARENT:
        visible["book"] = book_progress(job)
        active = job["progress"].get("active_chapter")
        if active and jobs and job["state"] == "RUNNING":
            child = jobs.get(active["job_id"])
            if child["input"].get("parent_job_id") == job["job_id"]:
                current = child
    visible["stage"] = (current["progress"].get("active_call") or {}).get("stage")
    at = now()
    elapsed = public_elapsed_seconds(job, at)
    if elapsed is not None:
        visible["elapsed_seconds"] = elapsed
    if timing := public_timing(current, at):
        visible["timing"] = timing
    if "book" not in visible and ("diagnostics" in job or current["progress"].get("atomic_parallel")):
        visible["diagnostics"] = job.get("diagnostics") or outcome_projection(job)
    if atomic := current["progress"].get("atomic_parallel"):
        visible["atomic_progress"] = {k: atomic[k] for k in ("workers", "total", "completed")}
        if "diagnostics" in visible:
            visible["atomic_progress"]["completed"] = visible["diagnostics"]["written"]
    visible["source"] = {k: job["input"][k] for k in ("file_id", "revision_id", "view_id")}
    from .generation_figure_delivery import POLICY
    if job["input"].get("illustration_policy") == POLICY:
        if job["state"] == "COMPLETED":
            visible.update(generation_state="complete",save_state="saved")
        elif job["progress"].get("managed_delivery"):
            visible.update(generation_state="complete",save_state="failed" if job["error_code"] else "ready")
        elif (job.get("result") or {}).get("stage") == "review":
            visible.update(generation_state=job["result"]["generation_state"],save_state="blocked",stage="review")
        elif job["progress"].get("managed_preparation"):
            visible.update(generation_state="draft",save_state="blocked",stage="figures")
        else:
            visible.update(generation_state="incomplete",save_state="not_requested")
    if job["state"] == "FAILED" and job["progress"].get("candidate"):
        visible.update(generation_state="complete", save_state="failed")
    if visible.get("diagnostics", {}).get("body") == "partial":
        visible["generation_state"] = "incomplete"
        if job["state"] == "COMPLETED":
            visible["save_state"] = "saved"
    return visible


def response(job, status=200, *, jobs=None):
    return JSONResponse(public_job(job, jobs=jobs), status_code=status, headers={"Cache-Control": "no-store"})


def install_generation_routes(app, require_actor, require_owner):
    router = APIRouter(prefix="/v1/note-generation", dependencies=[Depends(require_owner)])

    @router.get("/host/{job_id}/figures")
    def inspect_host_figures(job_id: str, actor: Annotated[Actor, Depends(require_actor)]):
        from .generation_host_managed import inspect
        return inspect(app.state.service,actor,job_id)

    @router.get("/host/{job_id}/figures/{figure_id}")
    def read_host_figure(job_id: str, figure_id: str, actor: Annotated[Actor, Depends(require_actor)]):
        from .generation_host_managed import inspect
        data, mime=inspect(app.state.service,actor,job_id,figure_id)
        return Response(data,media_type=mime,headers={"Cache-Control":"no-store"})

    @router.post("/host/{job_id}/figures/reconcile")
    def reconcile_host_figures(job_id: str, body: ReconcileFigures, actor: Annotated[Actor, Depends(require_actor)]):
        from .generation_host_managed import reconcile_local
        return reconcile_local(app,actor,job_id,body.model_dump())

    @router.post("/host/{job_id}/figures/review")
    def review_host_figures(job_id: str, body: FigureAudit, actor: Annotated[Actor, Depends(require_actor)]):
        from .generation_host_managed import review_local
        return review_local(app.state.service,actor,job_id,body.model_dump())

    @router.post("/book", status_code=202)
    def book(request: Request, body: GenerateBookRequest, actor: Annotated[Actor, Depends(require_actor)]):
        require_model_permission(request)
        if body.idempotency_key.startswith(CHAT_GENERATION_PREFIX):
            raise KnowledgeError("INVALID_INPUT", "对话提交键仅用于单篇笔记。", 422)
        return response(submit_book(app.state.generation, body.source_file_id, body.output_dir,
            body.idempotency_key, body.preview_hash, [x.model_dump() for x in body.outputs],
            [x.model_dump() for x in body.exclusions], actor=actor,
            allow_visual_cloud=body.allow_visual_cloud), 202)

    @router.post("/preview")
    def preview(body: PreviewPdfRequest, actor: Annotated[Actor, Depends(require_actor)]):
        require_owner_actor(actor)
        material = read_pdf_material(app.state.generation.service, body.source_file_id,
                                     actor=actor, allow_pending_visuals=True)
        return JSONResponse(service_document_output_preview(app.state.generation.service, material, body.document_kind),
                            headers={"Cache-Control": "no-store"})

    @router.post("/batch", status_code=202)
    def submit_batch(request: Request, body: GenerateBatchRequest, actor: Annotated[Actor, Depends(require_actor)]):
        require_owner_actor(actor)
        require_model_permission(request)
        if not body.allow_text_cloud:
            raise KnowledgeError("GENERATION_TEXT_CONSENT_REQUIRED", "请确认本批文本生成和保存。", 403)
        paths = {normalize_note_path(app.state.service, row.relative_path).casefold() for row in body.items}
        if len(paths) != len(body.items) or len({row.file_id for row in body.items}) != len(body.items):
            raise KnowledgeError("BATCH_DUPLICATE", "本批原件或笔记路径重复，请重新核对。", 409)
        from .workbench_agent_batch import confirm_batch, reconcile_batch
        tracked = confirm_batch(app.state.service.engine, actor, body)
        # Accept in the server request, independent of the tab. Each committed job is
        # independently recoverable by key, including after a partial response.
        results = []
        for row in body.items:
            if "authorization" not in request.headers:
                require_owner_actor(app.state.browser_sessions.authenticate(request, app.state.access))
                require_model_permission(request)
            source = row.model_dump(mode="json", include={"file_id", "revision_id", "view_id"})
            try:
                job = app.state.generation.submit_pdf(
                    source["file_id"], row.relative_path, f"batch:{body.turn}:{row.file_id}",
                    actor=actor, document_kind=row.document_kind, preview_hash=row.preview_hash,
                    allow_visual_cloud=body.allow_visual_cloud, expected_source=source,
                )
            except KnowledgeError as error:
                if error.status >= 500 or error.status == 401:
                    raise
                results.append({"code": error.code, "message": error.message})
            else:
                results.append({"job": public_job(job)})
        if tracked:
            reconcile_batch(app.state.service.engine, body.turn)
        return JSONResponse({"items": results}, status_code=202, headers={"Cache-Control": "no-store"})

    @router.post("", status_code=202)
    def submit(request: Request, body: GenerateNoteRequest, actor: Annotated[Actor, Depends(require_actor)]):
        # Existing bearer clients keep their contract. Browser writes must bind
        # to an observed preview, even if they did not come from the UI form.
        if ((body.chat_turn_id or ("authorization" not in request.headers and COOKIE in request.cookies))
                and (body.document_kind is None or body.preview_hash is None)):
            raise KnowledgeError("GENERATION_PREVIEW_REQUIRED", "请先确认当前原文的生成预览。", 422)
        expected_source = None
        require_model_permission(request)
        if body.chat_turn_id:
            if not body.allow_text_cloud:
                raise KnowledgeError("GENERATION_TEXT_CONSENT_REQUIRED", "请确认本次文本生成和保存。", 403)
            turn = ChatStore(app.state.service.engine).read(actor, str(body.chat_turn_id))
            intent = (turn["result"] or {}).get("generation")
            if (turn["status"] != "generation_ready" or not intent or intent["key"] != body.idempotency_key
                    or intent["source"]["file_id"] != body.source_file_id):
                raise KnowledgeError("CHAT_GENERATION_MISMATCH", "本次提交与对话选择的资料不一致。", 409)
            expected_source = intent["source"]
        elif body.idempotency_key.startswith(CHAT_GENERATION_PREFIX):
            raise KnowledgeError("INVALID_INPUT", "对话提交键须绑定原始轮次。", 422)
        return response(app.state.generation.submit_pdf(body.source_file_id, body.relative_path,
            body.idempotency_key, actor=actor, allow_visual_cloud=body.allow_visual_cloud,
            verification_pages=body.verification_pages, document_kind=body.document_kind,
            preview_hash=body.preview_hash, atomic_concurrency=body.atomic_concurrency,
            delivery_policy=body.delivery_policy, expected_source=expected_source), 202)

    @router.get("")
    def find(actor: Annotated[Actor, Depends(require_actor)],
             idempotency_key: Annotated[str, Query(min_length=1, max_length=128)]):
        return response(app.state.generation.find_job(idempotency_key, actor=actor), jobs=app.state.generation.jobs)

    @router.get("/{job_id}")
    def get(job_id: str, actor: Annotated[Actor, Depends(require_actor)]):
        return response(app.state.generation.get_job(job_id, actor=actor), jobs=app.state.generation.jobs)

    @router.get("/{job_id}/draft")
    def read_draft(job_id: str, actor: Annotated[Actor, Depends(require_actor)]):
        data = app.state.generation.read_blocked_draft(job_id, actor=actor)
        return Response(data, media_type="text/markdown", headers={"Cache-Control":"no-store"})

    @router.get("/{job_id}/figures")
    def inspect_figures(job_id: str, actor: Annotated[Actor, Depends(require_actor)]):
        return app.state.generation.inspect_figures(job_id,actor)

    @router.get("/{job_id}/figures/{figure_id}")
    def read_figure(job_id: str, figure_id: str, actor: Annotated[Actor, Depends(require_actor)]):
        data, mime = app.state.generation.inspect_figures(job_id,actor,figure_id=figure_id)
        return Response(data,media_type=mime,headers={"Cache-Control":"no-store"})

    @router.post("/{job_id}/figures/reconcile")
    def reconcile_figures(job_id: str, body: ReconcileFigures, actor: Annotated[Actor, Depends(require_actor)]):
        return app.state.generation.reconcile_figures(job_id,body.model_dump(),actor)

    @router.post("/{job_id}/figures/review")
    def review_figures(job_id: str, body: FigureAudit, actor: Annotated[Actor, Depends(require_actor)]):
        return app.state.generation.review_figures(job_id,body.model_dump(),actor)

    @router.post("/{job_id}/resume")
    def resume(request: Request, job_id: str, actor: Annotated[Actor, Depends(require_actor)],
               restart_blocked: Annotated[str | None, Query(pattern=r"^[0-9a-f]{64}$")] = None):
        require_model_permission(request)
        return response(app.state.generation.resume(job_id, actor=actor, restart_blocked=restart_blocked), 202)

    app.include_router(router)
