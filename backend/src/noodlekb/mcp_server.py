"""Expose the shared reading service through local Streamable HTTP MCP."""

from typing import Literal

from fastapi import FastAPI
from fastapi.security.utils import get_authorization_scheme_param
from mcp.server.fastmcp import Context, FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.server.fastmcp.tools.base import Tool
from mcp.types import ToolAnnotations
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from .errors import KnowledgeError


def create_mcp_app(app: FastAPI) -> tuple[FastMCP, ASGIApp]:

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

    async def search(
        ctx: Context, query: str, prefix: str | None = None,
        preset: Literal["fast", "enhanced"] | None = None,
    ) -> dict:
        """Find source passages in the authorized library.

        prefix restricts a library-relative directory/file; preset selects fast
        (raw query vector Top5, strictly above the configured cosine threshold,
        without generative LLM calls) or enhanced (query planning, bilingual
        BM25/vector fusion, rerank and per-question evidence selection).
        Both return preset, status, questions and results. Each result contains
        text, one-based question_ids, source_path and source_ref. Fast uses the
        original question; enhanced retains its planned questions even when empty.
        Fast status is matched or no_results for candidate presence. Enhanced
        retains the evidence selector's matched, partial or no_results coverage
        judgment; no_results means no returned evidence, never global absence.
        Question IDs retain each result's route; judgments are not a proof.
        Missing required cloud configuration or permission is an error, never a
        fallback. Fast requires query-embedding permission; enhanced additionally
        requires planning, rerank and evidence-body permission. Cloud permissions
        and score thresholds are trusted configuration, never tool arguments.
        """
        from .mcp_knowledge import search_evidence
        return await call_service(ctx, lambda *, actor: search_evidence(app, actor, query, prefix, preset))

    # The pinned SDK ignores extra arguments by default. Reject removed options
    # rather than silently treating an old/cloud-enabled call as a local search.
    tools = []
    for fn, annotation in ((search, ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=True)),):
        tool = Tool.from_function(fn, name="NoodleKB_Search", annotations=annotation)
        tool.fn_metadata.arg_model.model_config = tool.fn_metadata.arg_model.model_config | {"extra": "forbid"}
        tool.fn_metadata.arg_model.model_rebuild(force=True)
        tool.parameters = tool.fn_metadata.arg_model.model_json_schema(by_alias=True)
        tools.append(tool)
    mcp = FastMCP("NoodleKB", tools=tools, stateless_http=True, json_response=True, streamable_http_path="/")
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
