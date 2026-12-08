"""HTTP and progress-only SSE wiring for the single shared answer service."""
import asyncio
import json
from typing import Annotated, Literal

from fastapi import Depends
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from .access import Actor
from .errors import KnowledgeError


class RetrieveContextRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=512)
    prefix: str | None = Field(default=None, max_length=4096)
    kind: str | None = None
    top_k: int = Field(default=5, ge=1, le=5, strict=True)
    mode: str | None = None
    preset: Literal["fast", "enhanced"] | None = None
    allow_query_cloud: StrictBool = False
    allow_rerank_cloud: StrictBool = False
    expansion: Literal["none", "adjacent"] = "none"


class AskRequest(RetrieveContextRequest):
    allow_generation_cloud: StrictBool = False


def install_qa_routes(router, app, require_actor):
    @router.post("/retrieve-context")
    def retrieve(body: RetrieveContextRequest, actor: Annotated[Actor, Depends(require_actor)]):
        from fastapi.responses import JSONResponse
        result = app.state.service.retrieve_context(**body.model_dump(), actor=actor)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @router.post("/ask-knowledge")
    def ask(body: AskRequest, actor: Annotated[Actor, Depends(require_actor)]):
        from fastapi.responses import JSONResponse
        result = app.state.service.ask_knowledge(**body.model_dump(), actor=actor)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @router.post("/ask-knowledge/stream")
    async def ask_stream(body: AskRequest, actor: Annotated[Actor, Depends(require_actor)]):
        return answer_stream(app.state.service, actor, body.model_dump())


def answer_stream(service, actor, options, *, project=None):
    async def events():
        loop, queue = asyncio.get_running_loop(), asyncio.Queue()
        def enqueue(event, data):
            loop.call_soon_threadsafe(queue.put_nowait, (event, data))
        def work():
            try:
                result = service.ask_knowledge(
                    **options, actor=actor,
                    progress=lambda stage: enqueue("progress", {"stage": stage}),
                )
                enqueue("result", project(result) if project else result)
            except KnowledgeError as error:
                enqueue("error", {"code": error.code, "message": error.message})
            except Exception:
                enqueue("error", {"code": "INTERNAL_ERROR", "message": "问答暂不可用。"})
        task = asyncio.create_task(asyncio.to_thread(work))
        try:
            while True:
                event, data = await queue.get()
                yield "event: " + event + "\ndata: " + json.dumps(data, ensure_ascii=False) + "\n\n"
                if event in {"result", "error"}:
                    break
        finally:
            task.cancel()  # A bounded in-flight HTTP call may finish; no body is delivered after disconnect.
    return StreamingResponse(events(), media_type="text/event-stream", headers={
        "Cache-Control": "no-store", "X-Accel-Buffering": "no",
    })
