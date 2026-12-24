"""Small HTTP entry point; document behavior stays in FileService."""

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy import create_engine

from .workbench_chat_api import install_workbench_chat
from .projects import install_projects, stop_project_runs
from .workbench_reading import install_workbench_reading
from .workbench_discovery import install_workbench_discovery
from .workbench_preparation import install_preparation
from .workbench_organization import install_organization
from .workbench_session import BrowserSessions, COOKIE, COOKIE_ROUTES, install_workbench_sessions
from .access_logging import install_access_log_filter
from .errors import KnowledgeError
from .access import AccessService, Actor
from .folder_sync import sync_folder
from .jobs import PdfWorker
from .mcp_server import create_mcp_app
from .parsing import pdf_assets
from .parsing.mineru import MinerUParser
from .service import FileService
from .settings import Settings
from .qa_api import install_qa_routes
from .note_api import install_note_routes
from .navigation import install_navigation
from .concept_api import install_concepts
from .note_catalog import install_catalog
from .notes import NoteService
from .generation import GenerationService
from .generation_api import install_generation_routes
from .generation_model import GenerationModel
from .generation_vision_client import VisionConfig, VisionClient
from .generation_planning import SECTION_PLAN_VERSION
from .jobs.note_generation import NoteGenerationWorker


class SyncMarkdownRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    relative_path: str = Field(min_length=1, max_length=4096)


class IndexRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    prefix: str | None = Field(default=None, max_length=4096)


class EmbeddingIndexRequest(IndexRequest):
    allow_cloud: StrictBool = False


class SyncPdfRequest(SyncMarkdownRequest):
    allow_cloud: StrictBool = False


class PdfPermissionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    allow_cloud: StrictBool


class PdfImageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    view_id: str = Field(min_length=1, max_length=64)
    visual_id: str = Field(min_length=1, max_length=64)


class ClientCreateRequest(BaseModel):
    issue_mcp: StrictBool = False
    allow_mcp_notes: StrictBool = False
    model_config = ConfigDict(extra="forbid")
    client_id: str = Field(min_length=1, max_length=64)


class ClientEnabledRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


class ReadGrantRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    file_id: str = Field(min_length=1, max_length=36)
    revision_id: str = Field(min_length=1, max_length=36)
    view_id: str = Field(min_length=1, max_length=36)
    allowed: StrictBool


def create_app(settings: Settings | None = None, *, workbench_chat_model=None) -> FastAPI:
    """Uvicorn uses this factory; importing this module does not connect to a DB."""
    settings = settings or Settings.from_env()
    install_access_log_filter()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine = create_engine(settings.database_url, pool_pre_ping=True)
        from .index_profiles import IndexProfile, ReferenceTokenizer
        from .embeddings import EmbeddingConfig, EmbeddingClient
        tokenizer = ReferenceTokenizer(settings.tokenizer_path, settings.tokenizer_sha256) if settings.chunk_mode != "v2" else None
        profile = IndexProfile(settings.chunk_mode, tokenizer)
        embedding = EmbeddingClient(EmbeddingConfig(
            settings.embedding_api_key, settings.embedding_base_url,
            provider_id=settings.embedding_provider_id, model=settings.embedding_model,
            dimensions=settings.embedding_dimensions, input_version="title-section-body-v1",
            chunk_profile=profile.hash,
        )) if settings.embedding_api_key else None
        from .answers import AnswerClient, AnswerConfig
        answer = AnswerClient(AnswerConfig(
            settings.answer_api_key, settings.answer_base_url, model=settings.answer_model,
            provider_id=settings.answer_provider_id, input_token_limit=settings.answer_input_token_limit,
            max_output_tokens=settings.answer_max_output_tokens, timeout_seconds=settings.answer_timeout_seconds,
            review_max_output_tokens=settings.answer_reasoning_max_output_tokens,
        )) if settings.answer_api_key else None
        from .reranking import RerankClient, RerankConfig
        rerank = RerankClient(RerankConfig(settings.rerank_api_key, settings.rerank_endpoint,
                                          settings.rerank_model)) if settings.rerank_api_key else None
        from .query_translation import TranslationClient, TranslationConfig
        translation = TranslationClient(TranslationConfig(
            settings.translation_api_key, settings.translation_base_url, settings.translation_model,
            provider_id=settings.translation_provider_id,
        )) if settings.translation_api_key else None
        service = FileService(engine, settings.knowledge_root, settings.data_root,
                              index_profile=profile, embedding_client=embedding,
                              allow_query_cloud=settings.embedding_allow_query_cloud,
                              default_search_mode=settings.default_search_mode, answer_client=answer,
                              allow_generation_cloud=settings.answer_allow_generation_cloud,
                              rerank_client=rerank, allow_rerank_cloud=settings.rerank_allow_cloud,
                              translation_client=translation, allow_translation_cloud=settings.translation_allow_cloud,
                              fast_min_score=settings.fast_min_score, enhanced_min_score=settings.enhanced_min_score)
        from .qa_context import reference_count
        service.rerank_token_counter = tokenizer.count if tokenizer is not None else reference_count
        app.state.service = service
        app.state.mcp_profiles = settings.mcp_client_profiles
        app.state.mcp_host_vision_clients = settings.mcp_host_vision_clients
        app.state.mcp_host_candidate_clients = settings.mcp_host_candidate_clients
        app.state.mcp_host_publish_clients = settings.mcp_host_publish_clients
        app.state.mcp_file_projects = settings.mcp_file_projects
        from .mcp_control import load_policies
        service.mcp_host_publish_policy = lambda: app.state.mcp_host_publish_clients
        service.mcp_host_approval_policy = lambda: (app.state.mcp_host_vision_clients,app.state.mcp_host_candidate_clients)
        app.state.access = AccessService(service, settings.owner_key)
        parser = MinerUParser(settings.mineru_api_token) if settings.mineru_api_token else None
        app.state.pdf_parser = parser
        worker = PdfWorker(service, parser) if parser is not None else None
        note_worker = None
        note_answer = AnswerClient(AnswerConfig(settings.answer_api_key, settings.answer_base_url,
            model=settings.answer_model, provider_id=settings.answer_provider_id,
            input_token_limit=settings.note_generation_input_token_limit,
            max_output_tokens=settings.note_generation_max_output_tokens,
            draft_max_output_tokens=settings.note_generation_draft_max_output_tokens,
            review_max_output_tokens=settings.note_generation_review_max_output_tokens,
            timeout_seconds=settings.note_generation_timeout_seconds)) if settings.answer_api_key else None
        vision = VisionClient(VisionConfig(settings.vision_api_key, settings.vision_base_url, settings.vision_model,
            provider_id=settings.vision_provider_id, input_token_limit=settings.vision_input_token_limit, max_output_tokens=settings.vision_max_output_tokens,
            timeout_seconds=settings.vision_timeout_seconds,
            page_fragment_guidance=settings.vision_page_fragment_guidance)) if settings.vision_api_key else None
        try:
            # 迁移需要事先执行；应用只启动服务，不悄悄创建数据库表。
            service.start()
            load_policies(app, settings)
            app.state.notes = NoteService(service)
            app.state.generation = GenerationService(service,
                GenerationModel(note_answer, plan_version=SECTION_PLAN_VERSION, workflow_v4=True)
                if note_answer is not None else None,
                vision_client=vision, allow_vision_cloud=settings.vision_allow_cloud, pdf_parser=parser,
                vision_concurrency=settings.vision_concurrency,
                default_delivery_policy=settings.generation_delivery_policy)
            if answer is not None and service.allow_generation_cloud:
                note_worker = NoteGenerationWorker(app.state.generation, on_published=app.state.on_note_published)
                note_worker.start()
            if worker is not None:
                worker.start()
            async with mcp.session_manager.run():
                yield
        finally:
            try:
                await asyncio.to_thread(stop_project_runs, app)
                if note_worker is not None:
                    # Let the bounded current call finish before closing its DB/pool.
                    while not await asyncio.to_thread(note_worker.stop, 1):
                        await asyncio.sleep(0)
                if worker is not None and not await asyncio.to_thread(worker.stop):
                    logging.getLogger(__name__).warning("PDF worker is still closing a bounded provider request")
            finally:
                try:
                    service.close()
                finally:
                    try:
                        try:
                            if vision is not None:
                                vision.close()
                        finally:
                            if note_answer is not None:
                                note_answer.close()
                    finally:
                        engine.dispose()

    app = FastAPI(
        title="NoodleKB",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    bearer = HTTPBearer(auto_error=False)
    sessions = BrowserSessions()

    def require_actor(
        request: Request,
        response: Response,
        credential: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> Actor:
        route = getattr(request.scope.get("route"), "path", None)
        if ("authorization" not in request.headers and COOKIE in request.cookies
                and (request.method, route) in COOKIE_ROUTES):
            response.headers["Cache-Control"] = "no-store"
            return sessions.authenticate(request, app.state.access)
        return app.state.access.authenticate(credential.credentials if credential else None)

    def require_owner(actor: Annotated[Actor, Depends(require_actor)]) -> None:
        if not actor.is_owner:
            raise KnowledgeError("OWNER_REQUIRED", "此操作需要本人凭证。", 403)

    @app.exception_handler(KnowledgeError)
    async def knowledge_error_handler(request, error: KnowledgeError):
        headers = {"WWW-Authenticate": "Bearer"} if error.status == 401 else None
        return JSONResponse(
            status_code=error.status,
            content={"code": error.code, "message": error.message},
            headers=headers,
        )

    @app.exception_handler(RequestValidationError)
    async def invalid_request_handler(request, error: RequestValidationError):
        return JSONResponse(
            status_code=422,
            content={"code": "INVALID_REQUEST", "message": "请求参数格式不正确。"},
        )

    @app.get("/health")
    def health():
        return {"status": "alive"}

    private = APIRouter(prefix="/v1")

    @private.post("/sync-markdown", dependencies=[Depends(require_owner)])
    def sync_markdown(body: SyncMarkdownRequest):
        return app.state.service.sync_markdown(body.relative_path)

    @private.post("/folder-sync", dependencies=[Depends(require_owner)])
    def folder_sync():
        return sync_folder(app.state.service)

    @private.post("/sync-pdf", status_code=202, dependencies=[Depends(require_owner)])
    def sync_pdf(body: SyncPdfRequest):
        return app.state.service.sync_pdf(body.relative_path, body.allow_cloud)

    @private.get("/pdf-jobs/{job_id}", dependencies=[Depends(require_owner)])
    def get_pdf_job(job_id: str):
        return app.state.service.get_pdf_job(job_id)

    @private.put("/pdf-jobs/{job_id}/permission", dependencies=[Depends(require_owner)])
    def set_pdf_permission(job_id: str, body: PdfPermissionRequest):
        return app.state.service.set_pdf_permission(job_id, body.allow_cloud)

    @private.post("/pdf-jobs/{job_id}/retry", status_code=202, dependencies=[Depends(require_owner)])
    def retry_pdf_job(job_id: str):
        return app.state.service.retry_pdf_job(job_id)

    @private.post("/index", dependencies=[Depends(require_owner)])
    def index_documents(body: IndexRequest):
        return app.state.service.index_documents(prefix=body.prefix)

    @private.post("/index/embeddings", dependencies=[Depends(require_owner)])
    def index_embeddings(body: EmbeddingIndexRequest):
        return app.state.service.index_embeddings(prefix=body.prefix, allow_cloud=body.allow_cloud)

    @private.get("/search")
    def search(
        actor: Annotated[Actor, Depends(require_actor)],
        response: Response,
        query: Annotated[str, Query(min_length=1, max_length=512)],
        prefix: str | None = None,
        kind: str | None = None,
        top_k: Annotated[int, Query(ge=1, le=20)] = 5,
        mode: str | None = None,
        preset: str | None = None,
        allow_cloud: bool = False,
        allow_rerank_cloud: bool = False,
    ):
        response.headers["Cache-Control"] = "no-store"
        return app.state.service.search(query, prefix=prefix, kind=kind, top_k=top_k, actor=actor, mode=mode, allow_cloud=allow_cloud,
                                        allow_rerank_cloud=allow_rerank_cloud, preset=preset)

    @private.get("/files")
    def list_files(
        actor: Annotated[Actor, Depends(require_actor)],
        prefix: str | None = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
        offset: Annotated[int, Query(ge=0)] = 0,
    ):
        return app.state.service.list_files(actor=actor, prefix=prefix, limit=limit, offset=offset)

    @private.post("/files/{file_id}/pdf-images", dependencies=[Depends(require_owner)])
    def save_pdf_image(file_id: str, body: PdfImageRequest):
        data, media_type = pdf_assets.save_image(
            app.state.service, app.state.pdf_parser, file_id, body.view_id, body.visual_id,
        )
        return Response(data, media_type=media_type, headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    @private.get("/files/{file_id}/read")
    def read_revision(
        file_id: str,
        actor: Annotated[Actor, Depends(require_actor)],
        revision_id: Annotated[str | None, Query(min_length=1)] = None,
        line_start: Annotated[int | None, Query(ge=1)] = None,
        line_end: Annotated[int | None, Query(ge=1)] = None,
        view_id: Annotated[str | None, Query(min_length=1)] = None,
        page: Annotated[int | None, Query(ge=1)] = None,
    ):
        return app.state.service.read_revision(
            file_id, revision_id=revision_id, line_start=line_start, line_end=line_end, view_id=view_id, page=page,
            actor=actor,
        )

    @private.post("/clients", dependencies=[Depends(require_owner)], status_code=201)
    def create_client(body: ClientCreateRequest):
        return JSONResponse(app.state.access.create_client(**body.model_dump()), status_code=201, headers={"Cache-Control": "no-store"})

    @private.put("/clients/{client_id}/enabled", dependencies=[Depends(require_owner)])
    def set_client_enabled(client_id: str, body: ClientEnabledRequest):
        return app.state.access.set_enabled(client_id, body.enabled)

    @private.put("/clients/{client_id}/grants", dependencies=[Depends(require_owner)])
    def set_client_grant(client_id: str, body: ReadGrantRequest):
        return app.state.access.set_grant(client_id, body.file_id, body.revision_id, body.view_id, body.allowed)

    install_qa_routes(private, app, require_actor)
    app.include_router(private)
    install_note_routes(app, require_actor, require_owner)
    install_navigation(app, require_actor, require_owner)
    install_concepts(app, require_owner)
    install_catalog(app, require_owner)
    install_generation_routes(app, require_actor, require_owner)
    install_workbench_sessions(app, sessions)
    app.state.browser_sessions = sessions
    from .project_files import install_project_files
    install_project_files(app, require_owner)
    install_projects(app, require_owner)
    install_preparation(app, require_owner)
    install_organization(app, require_owner)
    install_workbench_reading(app, require_actor)
    install_workbench_discovery(app, require_actor)
    install_workbench_chat(app, require_actor, workbench_chat_model)
    from .host_activity import install_host_activity
    install_host_activity(app, require_owner)
    from .mcp_control import install_mcp_control
    install_mcp_control(app, require_owner)
    mcp, mcp_app = create_mcp_app(app, managed=True, enable_manage_files=True,
                                 enable_host_vision=True, enable_host_candidate=True, enable_host_publish=True)
    app.mount("/mcp", mcp_app)
    return app
