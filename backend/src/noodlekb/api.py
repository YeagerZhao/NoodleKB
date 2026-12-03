"""Small HTTP entry point; document behavior stays in FileService."""

import asyncio
import hmac
import logging
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, Query
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy import create_engine

from .errors import KnowledgeError
from .folder_sync import sync_folder
from .jobs import PdfWorker
from .parsing import pdf_assets
from .parsing.mineru import MinerUParser
from .service import FileService
from .settings import Settings


class SyncMarkdownRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    relative_path: str = Field(min_length=1, max_length=4096)


class SyncPdfRequest(SyncMarkdownRequest):
    allow_cloud: StrictBool = False


class PdfPermissionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    allow_cloud: StrictBool


class PdfImageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    view_id: str = Field(min_length=1, max_length=64)
    visual_id: str = Field(min_length=1, max_length=64)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Uvicorn uses this factory; importing this module does not connect to a DB."""
    settings = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine = create_engine(settings.database_url, pool_pre_ping=True)
        service = FileService(engine, settings.knowledge_root, settings.data_root)
        app.state.service = service
        parser = MinerUParser(settings.mineru_api_token) if settings.mineru_api_token else None
        app.state.pdf_parser = parser
        worker = PdfWorker(service, parser) if parser is not None else None
        try:
            # 迁移需要事先执行；应用只启动服务，不悄悄创建数据库表。
            service.start()
            if worker is not None:
                worker.start()
            yield
        finally:
            try:
                if worker is not None and not await asyncio.to_thread(worker.stop):
                    logging.getLogger(__name__).warning("PDF worker is still closing a bounded provider request")
            finally:
                try:
                    service.stop()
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

    def require_owner(
        credential: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> None:
        if credential is None or not hmac.compare_digest(
            credential.credentials.encode("utf-8"), settings.owner_key.encode("utf-8")
        ):
            raise KnowledgeError("AUTH_REQUIRED", "需要有效的本人凭证。", status=401)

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

    private = APIRouter(prefix="/v1", dependencies=[Depends(require_owner)])

    @private.post("/sync-markdown")
    def sync_markdown(body: SyncMarkdownRequest):
        return app.state.service.sync_markdown(body.relative_path)

    @private.post("/folder-sync")
    def folder_sync():
        return sync_folder(app.state.service)

    @private.post("/sync-pdf", status_code=202)
    def sync_pdf(body: SyncPdfRequest):
        return app.state.service.sync_pdf(body.relative_path, body.allow_cloud)

    @private.get("/pdf-jobs/{job_id}")
    def get_pdf_job(job_id: str):
        return app.state.service.get_pdf_job(job_id)

    @private.put("/pdf-jobs/{job_id}/permission")
    def set_pdf_permission(job_id: str, body: PdfPermissionRequest):
        return app.state.service.set_pdf_permission(job_id, body.allow_cloud)

    @private.post("/pdf-jobs/{job_id}/retry", status_code=202)
    def retry_pdf_job(job_id: str):
        return app.state.service.retry_pdf_job(job_id)

    @private.get("/files")
    def list_files():
        return app.state.service.list_files()

    @private.post("/files/{file_id}/pdf-images")
    def save_pdf_image(file_id: str, body: PdfImageRequest):
        data, media_type = pdf_assets.save_image(
            app.state.service, app.state.pdf_parser, file_id, body.view_id, body.visual_id,
        )
        return Response(data, media_type=media_type, headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    @private.get("/files/{file_id}/read")
    def read_revision(
        file_id: str,
        revision_id: Annotated[str | None, Query(min_length=1)] = None,
        line_start: Annotated[int | None, Query(ge=1)] = None,
        line_end: Annotated[int | None, Query(ge=1)] = None,
        view_id: Annotated[str | None, Query(min_length=1)] = None,
        page: Annotated[int | None, Query(ge=1)] = None,
    ):
        return app.state.service.read_revision(
            file_id, revision_id=revision_id, line_start=line_start, line_end=line_end, view_id=view_id, page=page
        )

    app.include_router(private)
    return app
