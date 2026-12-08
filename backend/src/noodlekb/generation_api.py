"""Owner-only asynchronous note generation; existing MCP contract is unchanged."""
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from .access import Actor
from .generation_document_plan import service_document_output_preview
from .generation_book_runner import submit_book
from .generation_host_publication import preview_host_candidate, publish_host_candidate
from .generation_material import read_pdf_material
from .note_contracts import require_owner as require_owner_actor


class PreviewPdfRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_file_id: str = Field(min_length=1, max_length=36)
    document_kind: Literal["auto", "lecture", "paper", "book"] = "auto"


class GenerateNoteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_file_id: str = Field(min_length=1, max_length=36)
    relative_path: str = Field(min_length=1, max_length=4096)
    idempotency_key: str = Field(min_length=1, max_length=128)
    document_kind: Literal["auto", "lecture", "paper"] | None = None
    preview_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    allow_visual_cloud: StrictBool = False
    verification_pages: list[StrictInt] | None = Field(default=None, max_length=32)
    atomic_concurrency: StrictInt | None = Field(default=None, ge=1, le=16)
    delivery_policy: Literal["graceful-closeout-v1"] | None = None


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


class ConfirmHostCandidateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    relative_path: str = Field(min_length=1, max_length=4096)
    idempotency_key: str = Field(min_length=1,max_length=128)
    candidate_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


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


def response(job, status=200):
    # Private Atom text and prompts are not a task-list response.
    visible = {k: job[k] for k in ("job_id", "state", "result", "error_code")}
    visible["stage"] = (job["progress"].get("active_call") or {}).get("stage")
    if "diagnostics" in job:
        visible["diagnostics"] = job["diagnostics"]
    if atomic := job["progress"].get("atomic_parallel"):
        visible["atomic_progress"] = {k: atomic[k] for k in ("workers", "total", "completed")}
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
    return JSONResponse(visible, status_code=status, headers={"Cache-Control": "no-store"})


def install_generation_routes(app, require_actor, require_owner):
    router = APIRouter(prefix="/v1/note-generation", dependencies=[Depends(require_owner)])

    @router.get("/host/{job_id}/candidate")
    def host_preview(job_id: str, actor: Annotated[Actor, Depends(require_actor)]):
        return JSONResponse(preview_host_candidate(app.state.generation.service,job_id,actor=actor),
                            headers={"Cache-Control":"no-store"})

    @router.post("/host/{job_id}/confirm")
    def host_confirm(job_id: str, body: ConfirmHostCandidateRequest, actor: Annotated[Actor, Depends(require_actor)]):
        return JSONResponse(publish_host_candidate(app.state.generation.service,job_id,body.candidate_sha256,
                            body.relative_path,body.idempotency_key,actor=actor),headers={"Cache-Control":"no-store"})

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
    def book(body: GenerateBookRequest, actor: Annotated[Actor, Depends(require_actor)]):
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

    @router.post("", status_code=202)
    def submit(body: GenerateNoteRequest, actor: Annotated[Actor, Depends(require_actor)]):
        return response(app.state.generation.submit_pdf(body.source_file_id, body.relative_path,
            body.idempotency_key, actor=actor, allow_visual_cloud=body.allow_visual_cloud,
            verification_pages=body.verification_pages, document_kind=body.document_kind,
            preview_hash=body.preview_hash, atomic_concurrency=body.atomic_concurrency,
            delivery_policy=body.delivery_policy), 202)

    @router.get("")
    def find(actor: Annotated[Actor, Depends(require_actor)],
             idempotency_key: Annotated[str, Query(min_length=1, max_length=128)]):
        return response(app.state.generation.find_job(idempotency_key, actor=actor))

    @router.get("/{job_id}")
    def get(job_id: str, actor: Annotated[Actor, Depends(require_actor)]):
        return response(app.state.generation.get_job(job_id, actor=actor))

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
    def resume(job_id: str, actor: Annotated[Actor, Depends(require_actor)]):
        return response(app.state.generation.resume(job_id, actor=actor), 202)

    app.include_router(router)
