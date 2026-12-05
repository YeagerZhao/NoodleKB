"""Expose the shared reading service through local Streamable HTTP MCP."""

from typing import Literal

from fastapi import FastAPI
from fastapi.security.utils import get_authorization_scheme_param
from mcp.server.fastmcp import Context, FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from .errors import KnowledgeError


def create_mcp_app(app: FastAPI) -> tuple[FastMCP, ASGIApp]:
    mcp = FastMCP("NoodleKB", stateless_http=True, json_response=True, streamable_http_path="/")
    read_only = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)

    async def call_service(ctx: Context, method, **kwargs):
        request = ctx.request_context.request
        actor = getattr(request.state, "noodle_actor", None) if request is not None else None
        if actor is None:
            raise ToolError("AUTH_REQUIRED: 需要有效的客户端凭证。")
        try:
            return await run_in_threadpool(method, actor=actor, **kwargs)
        except KnowledgeError as error:
            raise ToolError(f"{error.code}: {error.message}") from None
        except Exception:
            # FastMCP includes the exception text in its tool response.
            raise ToolError("INTERNAL_ERROR: 资料读取失败。") from None

    @mcp.tool(annotations=read_only)
    async def list_files(ctx: Context, prefix: str | None = None, limit: int = 50, offset: int = 0) -> list[dict]:
        """List files visible to this client, optionally within a library-relative prefix."""
        return await call_service(ctx, app.state.service.list_files, prefix=prefix, limit=limit, offset=offset)

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=True))
    async def search(
        ctx: Context, query: str, prefix: str | None = None,
        kind: str | None = None, top_k: int = 5,
        mode: str | None = None, allow_cloud: bool = False, allow_rerank_cloud: bool = False,
        preset: Literal["fast", "enhanced"] | None = None,
    ) -> dict:
        """Search current authorized text using lexical, vector, or hybrid mode.

        preset=fast uses only the original query vector; enhanced translates this
        query, uses bilingual BM25 and merged vectors, then weighted RRF and rerank.
        Presets cannot be combined with mode and return at most five matches.
        Translation has its own local policy; query and rerank egress remain explicit.
        A mandatory preset failure stops this call instead of returning partial hits.
        Vector/hybrid require local query egress policy plus allow_cloud=True,
        and send only this query text to the configured embedding provider.
        Reranking separately requires local policy and allow_rerank_cloud=True;
        hybrid mode sends the query plus its authorized candidate text to that provider.
        kind is MARKDOWN or PDF. Each match includes fixed revision/view IDs and
        read_args for the existing read tool. This does not generate an answer.
        """
        return await call_service(ctx, app.state.service.search, query=query,
                                  prefix=prefix, kind=kind, top_k=top_k, mode=mode, allow_cloud=allow_cloud,
                                  allow_rerank_cloud=allow_rerank_cloud, preset=preset)

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=True))
    async def ask_knowledge(
        ctx: Context, query: str, prefix: str | None = None,
        kind: str | None = None, top_k: int = 5, mode: str | None = None,
        allow_query_cloud: bool = False, allow_generation_cloud: bool = False,
        allow_rerank_cloud: bool = False, expansion: Literal["none", "adjacent"] = "none",
        preset: Literal["fast", "enhanced"] | None = None,
    ) -> dict:
        """Answer using one authorized search, fixed reads, and at most one generation.

        preset optionally selects the same fast/enhanced retrieval as search.
        Generation sends the question and actual context to the configured answer
        provider and requires local policy plus allow_generation_cloud=True.
        Query embedding separately requires allow_query_cloud=True plus its local
        policy. Reranking has its own local policy and allow_rerank_cloud=True;
        it sends query and authorized hybrid candidate text. Returned citations pin source revision, view, and source location.
        Missing evidence is reported; this tool does not autonomously search again.
        """
        return await call_service(ctx, app.state.service.ask_knowledge, query=query,
                                  prefix=prefix, kind=kind, top_k=top_k, mode=mode,
                                  allow_query_cloud=allow_query_cloud,
                                  allow_generation_cloud=allow_generation_cloud,
                                  allow_rerank_cloud=allow_rerank_cloud, expansion=expansion, preset=preset)

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=True))
    async def retrieve_context(
        ctx: Context, query: str, prefix: str | None = None, kind: str | None = None,
        top_k: int = 5, mode: str | None = None, allow_query_cloud: bool = False,
        allow_rerank_cloud: bool = False, expansion: Literal["none", "adjacent"] = "none",
        preset: Literal["fast", "enhanced"] | None = None,
    ) -> dict:
        """Return one trusted search plus bounded fixed-source context, without generation.

        preset optionally selects the same fast/enhanced retrieval as search.
        adjacent optionally adds one complete neighbor per side within a saved
        heading occurrence (and one PDF page). Query embedding and reranking
        keep separate local and per-call egress permissions. Original matches
        remain unchanged; context citations pin every actually included span.
        """
        return await call_service(ctx, app.state.service.retrieve_context, query=query,
                                  prefix=prefix, kind=kind, top_k=top_k, mode=mode,
                                  allow_query_cloud=allow_query_cloud,
                                  allow_rerank_cloud=allow_rerank_cloud, expansion=expansion, preset=preset)

    @mcp.tool(annotations=read_only)
    async def read(
        ctx: Context,
        file_id: str,
        revision_id: str | None = None,
        view_id: str | None = None,
        line_start: int | None = None,
        line_end: int | None = None,
        page: int | None = None,
    ) -> dict:
        """Read a visible file and return its revision and view IDs. Use a revision or view ID to pin the read.

        Markdown uses inclusive, one-based line ranges. PDF uses a one-based physical page number.
        """
        return await call_service(
            ctx,
            app.state.service.read_revision,
            file_id=file_id,
            revision_id=revision_id,
            view_id=view_id,
            line_start=line_start,
            line_end=line_end,
            page=page,
        )

    streamable_app = mcp.streamable_http_app()

    async def authenticated_app(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await streamable_app(scope, receive, send)
            return

        try:
            values = Headers(scope=scope).getlist("authorization")
            scheme, token = get_authorization_scheme_param(values[0] if len(values) == 1 else None)
            actor = None
            if scheme.lower() == "bearer" and token:
                actor = await run_in_threadpool(app.state.access.authenticate, token)
            if actor is None:
                raise KnowledgeError("AUTH_REQUIRED", "需要有效的客户端凭证。", 401)
        except KnowledgeError as error:
            response = JSONResponse(
                {"code": error.code, "message": error.message},
                status_code=error.status,
                headers={"WWW-Authenticate": "Bearer"} if error.status == 401 else None,
            )
            await response(scope, receive, send)
            return

        scope.setdefault("state", {})["noodle_actor"] = actor
        await streamable_app(scope, receive, send)

    return mcp, authenticated_app
