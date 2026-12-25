"""Expose the shared reading service through local Streamable HTTP MCP."""

import base64
import json
import logging
from time import perf_counter
from typing import Literal

from fastapi import FastAPI
from fastapi.security.utils import get_authorization_scheme_param
from mcp.server.fastmcp import Context, FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.server.fastmcp.tools.base import Tool
from mcp.types import ImageContent, TextContent, ToolAnnotations
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from .errors import KnowledgeError
from .generation_vision_material import VisualPage
from .mcp_policy import profile_for


def _allowed(name, caps):
    if name == "NoodleKB_Search":
        return bool({"sources", "notes"} & caps)
    if name in {"NoodleKB_HostCandidatePrepare", "NoodleKB_HostCandidatePublish"}:
        return "publish" in caps
    if name.startswith("NoodleKB_HostVision"):
        return "generate" in caps or "vision" in caps
    if name.startswith("NoodleKB_HostCandidate"):
        return "generate" in caps
    return {"NoodleKB_ManageFiles": "files", "NoodleKB_EditNote": "edit",
            "NoodleKB_RequestAccess": "request"}.get(name) in caps


class ScopedMCP(FastMCP):
    """Discovery is per request. Never mutate the SDK's shared tool registry."""

    def _search_tool(self, tool, state):
        # Describe exactly the choices allowed by the same grant snapshot used
        # at dispatch. Older clients may retain a cached schema, so call_tool
        # and search_evidence must still enforce the policy independently.
        tool = tool.model_copy(deep=True)
        schema = tool.inputSchema
        props = schema["properties"]
        targets = [name for name in ("sources", "notes") if name in state.mcp_caps]
        props["target"]["enum"] = targets
        description = ["Search authorized material. Optional prefix limits the library-relative path."]
        if "sources" in targets:
            profile = profile_for(self.library, state.noodle_actor, state.mcp_policy)
            presets = [p for p in ("fast", "enhanced") if p in profile.allowed_presets]
            props["preset"]["anyOf"] = [{"type": "string", "enum": presets}, {"type": "null"}]
            description.append(f"Sources return text, source_path and source_ref. Default preset is {profile.default_preset}.")
            if "fast" in presets:
                description.append("Fast matches up to five passages by vector similarity.")
            if "enhanced" in presets:
                description.append("Enhanced combines lexical and vector search, reranking and evidence review.")
        else:
            # The wire default is sources. A notes-only client must explicitly
            # select notes, for which no search preset is accepted.
            props["target"].pop("default", None)
            schema["required"].append("target")
            del props["preset"]
        if "notes" in targets:
            description.append("Use target=notes without preset for local search of saved note titles and text.")
        description.append("Cite only returned locations. If searches stop yielding new evidence, report the gap "
                           "within the accessible material, not global absence.")
        tool.description = " ".join(description)
        return tool

    async def list_tools(self):
        tools = await super().list_tools()
        state = self.get_context().request_context.request.state
        return [self._search_tool(tool, state) if tool.name == "NoodleKB_Search" else tool
                for tool in tools if _allowed(tool.name, state.mcp_caps)]

    async def call_tool(self, name, arguments):
        from .mcp_control import record_call
        state = self.get_context().request_context.request.state
        started = perf_counter()
        arguments = arguments or {}
        action = arguments.get("action", arguments.get("target", "sources" if name == "NoodleKB_Search" else ""))
        if action not in ("read", "propose", "status", "inspect", "plan", "apply", "sources", "notes"):
            action = ""
        outcome = "invalid"
        try:
            if not _allowed(name, state.mcp_caps):
                outcome = "denied"
                code = "FILE_MANAGEMENT_NOT_ALLOWED" if name == "NoodleKB_ManageFiles" else "MCP_TOOL_NOT_ALLOWED"
                raise ToolError(f"{code}: 客户端未获此工具授权。")
            if name == "NoodleKB_Search" and arguments.get("target", "sources") not in ("sources", "notes"):
                raise ToolError("INVALID_FILTER: 检索对象无效。")
            if name == "NoodleKB_Search" and arguments.get("target", "sources") not in state.mcp_caps:
                outcome = "denied"
                raise ToolError("MCP_TARGET_NOT_ALLOWED: 客户端未获此类检索授权。")
            value = await super().call_tool(name, arguments)
            outcome = "ok"
            return value
        finally:
            try:
                await run_in_threadpool(record_call, self.library, state.noodle_actor.client_id,
                    name if name in self.known_tools else "unknown", action, getattr(state, "mcp_result", outcome),
                    round((perf_counter() - started) * 1000))
            except Exception:
                logging.getLogger(__name__).error("MCP audit storage unavailable")


def create_mcp_app(app: FastAPI, *, enable_host_vision=False, enable_host_candidate=False,
                   enable_host_publish=False, enable_manage_files=False, managed=False) -> tuple[FastMCP, ASGIApp]:

    async def call_service(ctx: Context, method, **kwargs):
        request = ctx.request_context.request
        actor = getattr(request.state, "noodle_actor", None) if request is not None else None
        if actor is None:
            raise ToolError("AUTH_REQUIRED: 需要有效的客户端凭证。")
        def execute():
            if request.state.mcp_read:
                return method(actor=actor, **kwargs)
            from .mcp_control import verify_version
            with app.state.mcp_control_lock:
                verify_version(app, actor, request.state.mcp_version)
                return method(actor=actor, **kwargs)
        try:
            reply = await run_in_threadpool(execute)
            if isinstance(reply, dict):
                for key in ("save_state", "state", "status"):
                    if key in reply and isinstance(reply[key], str):
                        request.state.mcp_result = reply[key][:64]
                        break
            return reply
        except KnowledgeError as error:
            request.state.mcp_result = error.code[:64]
            raise ToolError(f"{error.code}: {error.message}") from None
        except Exception:
            # FastMCP includes the exception text in its tool response.
            raise ToolError("INTERNAL_ERROR: 资料读取失败。") from None

    async def search(
        ctx: Context, query: str, prefix: str | None = None,
        preset: Literal["fast", "enhanced"] | None = None,
        target: Literal["sources", "notes"] = "sources",
    ) -> dict:
        """Find source passages in the authorized library.

        For saved note discovery set target="notes". This mode searches current
        authorized note titles and text locally, returns note revision identifiers,
        and does not use preset or represent notes as independent source evidence.

        prefix restricts a library-relative source directory/file; preset selects fast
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
        ctx.request_context.request.state.mcp_read = True
        if target == "notes":
            if preset is not None:
                raise ToolError("INVALID_FILTER: 笔记检索是本地模式，不使用 preset。")
            from .note_search import find_notes
            rows = await call_service(ctx, lambda *, actor: find_notes(app.state.service, actor, query, prefix=prefix))
            notes = [{key: row[key] for key in ("note_id", "note_revision_id", "title", "text", "note_locator", "source_stale")}
                     | {"source": {key: row[key] for key in ("file_id", "revision_id", "view_id")}}
                     for row in rows]
            return {"target": "notes", "status": "matched" if notes else "no_results", "results": notes}
        from .mcp_knowledge import search_evidence
        policy = ctx.request_context.request.state.mcp_policy
        return await call_service(ctx, lambda *, actor: search_evidence(app, actor, query, prefix, preset, policy=policy))

    async def host_start(ctx: Context, source_ref: str, request_key: str,
                         pages: list[int] | None = None) -> dict:
        """Start fixed PDF vision for note generation (cannot publish a note).

        Workflow to generate a study note from a library PDF:
        1. Call NoodleKB_Search first to locate the target PDF's fixed source_ref.
           If nothing matches, tell the user; if multiple similar documents match,
           ask the user to choose rather than guessing.
        2. Call NoodleKB_HostVisionStart with that source_ref and a unique request_key,
           omitting pages (pages=None) so the server automatically selects all registered
           visual pages (up to 24 before local table screening) and skips complete pure-table
           HTML pages. Confirmed 0-figure text PDFs complete immediately (state='COMPLETED').
        3. If state is not COMPLETED, loop NoodleKB_HostVisionClaimBatch (max_pages=2..4)
           or NoodleKB_HostVisionClaim and submit each page with NoodleKB_HostVisionSubmit
           based on actual returned PNG pixels.
        4. Proceed to NoodleKB_HostCandidateStart with protocol_version='host-note-candidate-v2'.
        """
        from . import generation_host_probe as host
        return await call_service(ctx, lambda *, actor: host.start(app, actor, source_ref, pages, request_key))

    async def host_claim(ctx: Context, job_id: str, claim_key: str) -> list[TextContent | ImageContent]:
        """Claim one fixed page and receive its actual PNG plus a structured observation schema."""
        from . import generation_host_probe as host
        details, image = await call_service(ctx, lambda *, actor: host.claim(app, actor, job_id, claim_key))
        result = [TextContent(type="text", text=json.dumps(details, ensure_ascii=False))]
        if image is not None:
            result.append(ImageContent(type="image", mimeType="image/png",
                                       data=base64.b64encode(image).decode("ascii")))
        return result

    async def host_claim_batch(ctx: Context, job_id: str, claim_key: str,
                               max_pages: int = 2) -> list[TextContent | ImageContent]:
        """Claim up to four fixed PNGs; submit each page with its own lease and key."""
        from . import generation_host_probe as host
        details, images = await call_service(ctx, lambda *, actor: host.claim_batch(
            app, actor, job_id, claim_key, max_pages))
        return [TextContent(type="text", text=json.dumps(details, ensure_ascii=False)),
                *[ImageContent(type="image", mimeType="image/png",data=base64.b64encode(i).decode("ascii"))
                  for i in images]]

    async def host_submit(ctx: Context, job_id: str, lease_id: str, input_sha256: str,
                          submit_key: str, result: VisualPage) -> dict:
        """Submit one validated page observation. Replaying accepted content is idempotent."""
        from . import generation_host_probe as host
        return await call_service(ctx, lambda *, actor: host.submit(app, actor, job_id, lease_id,
                                      input_sha256, submit_key, result.model_dump()))


    async def candidate_start(ctx: Context, evidence_job_id: str, request_key: str,
                              protocol_version: Literal["host-note-candidate-v2"] = "host-note-candidate-v2",
                              document_kind: str | None = None) -> dict:
        """Start a draft-only host note from a completed visual evidence_job_id.

        Protocol v2 is the default and only supported candidate protocol. Pass
        document_kind='lecture' or 'paper'. Then loop NoodleKB_HostCandidateClaim
        and NoodleKB_HostCandidateSubmit until Claim returns state='candidate_ready'.
        In the plan, assign every unit_id exactly once to a task's primary_unit_ids.
        Use omissions={} unless eligibility for omission is explicitly established.
        Reuse the current lease to correct a rejected submission.
        Stop at candidate_ready when publish tools are not enabled; do not claim to have published.
        """
        from . import generation_host_candidate_ledger as host
        return await call_service(ctx, lambda *, actor: host.start(app,actor,evidence_job_id,request_key,protocol_version,document_kind))

    async def candidate_claim(ctx: Context, job_id: str, claim_key: str) -> dict:
        """Claim a single stage. Returns only the fixed evidence needed for it."""
        from . import generation_host_candidate_ledger as host
        return await call_service(ctx, lambda *, actor: host.claim(app,actor,job_id,claim_key))

    async def candidate_submit(ctx: Context, job_id: str, lease_id: str, input_sha256: str,
                               submit_key: str, result: dict) -> dict:
        """Submit structured output for the current stage. Cannot publish.

        For a review blocker, set atom_key and location to an exact
        (atom_key, block_key) pair from the claimed input.blocks. Do not use
        a heading, page number, or prose summary as the block location.
        Evidence IDs identify source data, not the affected draft block.
        """
        from . import generation_host_candidate_ledger as host
        return await call_service(ctx, lambda *, actor: host.submit(app,actor,job_id,lease_id,input_sha256,submit_key,result))

    async def candidate_prepare(ctx: Context, job_id: str, relative_path: str) -> dict:
        """Prepare the candidate for publication in your authorized notes/mcp/<client_id>/ directory.

        If review_required is true, report the job_id and figure_count and stop.
        The owner must review these figures in the Web workbench. After approval,
        repeat Prepare with the same job_id and path. Only save_state='ready'
        allows Publish. A blocked or ready draft is not a saved note.
        """
        from . import generation_host_managed as host
        return await call_service(ctx, lambda *, actor: host.prepare(app,actor,job_id,relative_path))

    async def candidate_publish(ctx: Context, job_id: str, delivery_sha256: str, relative_path: str) -> dict:
        """Create the exact frozen note only with scoped publish authorization."""
        from . import generation_host_managed as host
        return await call_service(ctx, lambda *, actor: host.publish(app,actor,job_id,delivery_sha256,relative_path))

    # The pinned SDK ignores extra arguments by default. Reject removed options
    # rather than silently treating an old/cloud-enabled call as a local search.
    tools = []
    descriptions = [("NoodleKB_Search", search, ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=True))]
    if enable_manage_files:
        from .mcp_files import file_tool
        descriptions.append(("NoodleKB_ManageFiles", file_tool(app, call_service),
                             ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=False)))
    if enable_host_vision:
        stateful = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)
        descriptions.extend([("NoodleKB_HostVisionStart", host_start, stateful),
                             ("NoodleKB_HostVisionClaim", host_claim, stateful),
                             ("NoodleKB_HostVisionClaimBatch", host_claim_batch, stateful),
                             ("NoodleKB_HostVisionSubmit", host_submit, stateful)])
    if enable_host_candidate:
        stateful = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)
        descriptions.extend([("NoodleKB_HostCandidateStart",candidate_start,stateful),
                             ("NoodleKB_HostCandidateClaim",candidate_claim,stateful),
                             ("NoodleKB_HostCandidateSubmit",candidate_submit,stateful)])
    if enable_host_publish:
        stateful = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)
        descriptions.extend([("NoodleKB_HostCandidatePrepare",candidate_prepare,stateful),
                             ("NoodleKB_HostCandidatePublish",candidate_publish,stateful)])
    if managed:
        from .mcp_control import access_tool
        from .mcp_edit import edit_tool
        proposal = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)
        descriptions.extend([("NoodleKB_EditNote", edit_tool(app, call_service), proposal),
                             ("NoodleKB_RequestAccess", access_tool(app, call_service), proposal)])
    for name, fn, annotation in descriptions:
        tool = Tool.from_function(fn, name=name, annotations=annotation)
        tool.fn_metadata.arg_model.model_config = tool.fn_metadata.arg_model.model_config | {"extra": "forbid"}
        tool.fn_metadata.arg_model.model_rebuild(force=True)
        tool.parameters = tool.fn_metadata.arg_model.model_json_schema(by_alias=True)
        tools.append(tool)
    mcp = (ScopedMCP if managed else FastMCP)("NoodleKB", tools=tools, stateless_http=True, json_response=True, streamable_http_path="/")
    if managed:
        mcp.library = app
        mcp.known_tools = {tool.name for tool in tools}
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
                actor, version, policy = await run_in_threadpool(app.state.access.authenticate_mcp, token)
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

        from .mcp_control import capabilities
        scope.setdefault("state", {}).update(noodle_actor=actor, mcp_version=version,
            mcp_caps=capabilities(app, actor, policy), mcp_policy=policy, mcp_read=False)
        await streamable_app(scope, receive, send)

    return mcp, authenticated_app
