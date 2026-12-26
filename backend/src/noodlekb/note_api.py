"""HTTP access to source-bound notes and private standalone records."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from .access import Actor
from .note_search import find_standalone_notes


class StandaloneNoteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    idempotency_key: str = Field(min_length=1, max_length=128)
    relative_path: str = Field(min_length=1, max_length=4096)
    title: str = Field(min_length=1, max_length=256)
    markdown: str = Field(min_length=1, max_length=5 * 1024 * 1024)


class EditStandaloneNoteRequest(StandaloneNoteRequest):
    base_revision_id: str = Field(min_length=1, max_length=36)


class CreateNoteRequest(StandaloneNoteRequest):
    source_file_id: str = Field(min_length=1, max_length=36)
    source_revision_id: str = Field(min_length=1, max_length=36)
    source_view_id: str = Field(min_length=1, max_length=36)
    source_scope: dict[str, Any]


class EditNoteRequest(CreateNoteRequest):
    base_revision_id: str = Field(min_length=1, max_length=36)


def _response(result):
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


def install_note_routes(app, require_actor, require_owner):
    router = APIRouter(prefix="/v1")

    @router.get("/workbench/standalone-notes", dependencies=[Depends(require_owner)])
    def standalone_notes(
        actor: Annotated[Actor, Depends(require_actor)],
        q: Annotated[str, Query(max_length=512)] = "",
        offset: Annotated[int, Query(ge=0, le=2_147_483_647)] = 0,
        history_of: Annotated[str | None, Query(min_length=1, max_length=36)] = None,
    ):
        return _response(find_standalone_notes(app.state.service, actor, q, offset=offset, history_of=history_of))

    @router.post("/workbench/standalone-notes", dependencies=[Depends(require_owner)], status_code=201)
    def create_standalone(body: StandaloneNoteRequest, actor: Annotated[Actor, Depends(require_actor)]):
        return JSONResponse(
            app.state.notes.save_standalone(**body.model_dump(), actor=actor),
            status_code=201, headers={"Cache-Control": "no-store"},
        )

    @router.put("/workbench/standalone-notes/{note_id}", dependencies=[Depends(require_owner)])
    def edit_standalone(note_id: str, body: EditStandaloneNoteRequest, actor: Annotated[Actor, Depends(require_actor)]):
        return _response(app.state.notes.save_standalone(note_id=note_id, **body.model_dump(), actor=actor))

    @router.post("/notes", dependencies=[Depends(require_owner)], status_code=201)
    def create_note(body: CreateNoteRequest, actor: Annotated[Actor, Depends(require_actor)]):
        return JSONResponse(
            app.state.notes.create_note(**body.model_dump(), actor=actor),
            status_code=201, headers={"Cache-Control": "no-store"},
        )

    @router.put("/notes/{note_id}", dependencies=[Depends(require_owner)])
    def edit_note(note_id: str, body: EditNoteRequest, actor: Annotated[Actor, Depends(require_actor)]):
        return _response(app.state.notes.edit_note(note_id, **body.model_dump(), actor=actor))

    @router.get("/notes/{note_id}")
    def read_note(
        note_id: str,
        actor: Annotated[Actor, Depends(require_actor)],
        revision_id: Annotated[str | None, Query(min_length=1, max_length=36)] = None,
        include_outline: bool = False,
    ):
        return _response(app.state.notes.read_note(note_id, revision_id=revision_id, actor=actor,
                                                   include_outline=include_outline))

    @router.get("/note-operations", dependencies=[Depends(require_owner)])
    def find_operation(
        actor: Annotated[Actor, Depends(require_actor)],
        idempotency_key: Annotated[str, Query(min_length=1, max_length=128)],
    ):
        return _response(app.state.notes.find_operation(idempotency_key, actor=actor))

    @router.get("/note-operations/{operation_id}", dependencies=[Depends(require_owner)])
    def get_operation(operation_id: str, actor: Annotated[Actor, Depends(require_actor)]):
        return _response(app.state.notes.get_operation(operation_id, actor=actor))

    @router.post("/note-operations/{operation_id}/recover", dependencies=[Depends(require_owner)])
    def recover_operation(operation_id: str, actor: Annotated[Actor, Depends(require_actor)]):
        return _response(app.state.notes.recover_operation(operation_id, actor=actor))

    @router.post("/note-operations/{operation_id}/cancel", dependencies=[Depends(require_owner)])
    def cancel_operation(operation_id: str, actor: Annotated[Actor, Depends(require_actor)]):
        return _response(app.state.notes.cancel_operation(operation_id, actor=actor))

    app.include_router(router)
