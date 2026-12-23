"""Read-only workbench projection for fixed source and saved note revisions."""
from collections import OrderedDict
from hashlib import sha256
import os
from pathlib import Path
import re
import stat
from threading import Lock
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask

from .access import Actor, require_read
from .errors import KnowledgeError
from .generation_figure_delivery import image_identity
from .generation_reading_export import FENCE
from .models import FileRevision, ParsedView, SourceFile
from .note_files import require_note_edit_supported
from .note_models import Note, NoteRevision
from .service import check_unlinked_path

HEADERS = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
CHUNK = 256 * 1024
ASSET = re.compile(r"\.noodle-assets/([a-zA-Z0-9_-]{1,64})/([a-f0-9]{64})\.(png|jpg|webp)")
ASSET_LINE = re.compile(r" {0,3}!\[[^\]\r\n]*\]\(([^()\s]+)\)[ \t]*")
MIME = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}


def missing():
    return KnowledgeError("FILE_NOT_FOUND", "找不到获授权的资料或版本。", 404)


def associated_notes(session, actor, file_id, revision_id, view_id):
    """The reader and conditional chat actions use the same exact-source relation."""
    source = session.get(FileRevision, revision_id)
    view = session.get(ParsedView, view_id)
    if not source or source.file_id != file_id or not view or view.revision_id != revision_id:
        raise missing()
    require_read(session, actor, file_id, revision_id, view_id)
    query = (select(Note.note_id, NoteRevision.revision_id, NoteRevision.title)
             .join(NoteRevision, Note.current_revision_id == NoteRevision.revision_id)
             .where(Note.source_file_id == file_id, NoteRevision.source_revision_id == revision_id,
                    NoteRevision.source_view_id == view_id)
             .order_by(NoteRevision.title, Note.note_id).limit(100))
    return [dict(row) for row in session.execute(query).mappings()]


def _stats(handle):
    s = os.fstat(handle.fileno())
    return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)


class VerifiedPdf:
    """Cache a verification only for the same open file identity and metadata."""
    def __init__(self):
        self._known = OrderedDict()
        self._lock = Lock()

    def open(self, service, revision):
        ref = Path(revision.snapshot_ref)
        if revision.snapshot_ref != f"snapshots/{revision.content_sha256}.pdf":
            raise KnowledgeError("SNAPSHOT_CORRUPTED", "PDF 快照引用不合法。", 409)
        try:
            check_unlinked_path(service.data_root, ref)
            path = service.data_root / ref
            status = path.lstat()
            if not stat.S_ISREG(status.st_mode):
                raise OSError("not a regular file")
            handle = path.open("rb")
        except OSError:
            raise KnowledgeError("SNAPSHOT_MISSING", "固定 PDF 快照不可用。", 409) from None
        try:
            key = (ref.as_posix(), revision.content_sha256, _stats(handle))
            if key[2][2] != revision.byte_size:
                raise KnowledgeError("SNAPSHOT_CORRUPTED", "PDF 快照大小与修订不符。", 409)
            with self._lock:
                if key not in self._known:
                    digest = sha256()
                    for block in iter(lambda: handle.read(CHUNK), b""):
                        digest.update(block)
                    if digest.hexdigest() != revision.content_sha256 or _stats(handle) != key[2]:
                        raise KnowledgeError("SNAPSHOT_CORRUPTED", "PDF 快照内容与修订不符。", 409)
                    self._known[key] = None
                    if len(self._known) > 32:
                        self._known.popitem(last=False)
                self._known.move_to_end(key)
            return handle
        except BaseException:
            handle.close()
            raise


def byte_range(header, size):
    match = re.fullmatch(r"bytes=(\d{0,18})-(\d{0,18})", header)
    if not match or size <= 0 or not any(match.groups()):
        return None
    lo, hi = match.groups()
    if not lo:
        suffix = int(hi)
        return (max(0, size - suffix), size - 1) if suffix else None
    start = int(lo)
    end = min(int(hi), size - 1) if hi else size - 1
    return (start, end) if start <= end else None


def _asset_links(markdown):
    fence = None
    for line in markdown.splitlines():
        marker = FENCE.match(line)
        if marker:
            run = marker[1]
            if fence is None:
                fence = run
            elif run[0] == fence[0] and len(run) >= len(fence) and not line[marker.end():].strip():
                fence = None
        elif fence is None and (match := ASSET_LINE.fullmatch(line)) and ASSET.fullmatch(match[1]):
            yield match[1]


def install_workbench_reading(app, require_actor):
    routes = APIRouter(prefix="/v1/workbench")
    verifier = VerifiedPdf()

    @routes.get("/capabilities")
    def capabilities(actor: Annotated[Actor, Depends(require_actor)]):
        can_edit = actor.is_owner
        if can_edit:
            try:
                require_note_edit_supported()
            except KnowledgeError as error:
                if error.code != "NOTE_EDIT_UNSUPPORTED":
                    raise
                can_edit = False
        return JSONResponse({"edit_saved_note":can_edit}, headers=HEADERS)

    @routes.get("/sources/{file_id}/pdf-bytes")
    def read_pdf(request: Request, file_id: str, actor: Annotated[Actor, Depends(require_actor)],
                 revision_id: Annotated[str, Query(min_length=1, max_length=36)],
                 view_id: Annotated[str, Query(min_length=1, max_length=36)]):
        service = app.state.service
        with Session(service.engine) as session:
            file, revision, view = (session.get(SourceFile, file_id), session.get(FileRevision, revision_id),
                                    session.get(ParsedView, view_id))
            if (not file or file.kind != "PDF" or not revision or revision.file_id != file_id
                    or not view or view.revision_id != revision_id):
                raise missing()
            require_read(session, actor, file_id, revision_id, view_id)
            size = revision.byte_size
            etag = f'"{revision.content_sha256}"'
            handle = verifier.open(service, revision)
        headers = HEADERS | {"Accept-Ranges": "bytes", "ETag": etag, "Content-Security-Policy": "sandbox"}
        ranges = request.headers.getlist("range")
        if ranges and request.headers.get("if-range", etag) == etag:
            span = byte_range(ranges[0], size) if len(ranges) == 1 else None
            if span is None:
                handle.close()
                return Response(status_code=416, headers=headers | {"Content-Range": f"bytes */{size}"})
            start, end = span
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
            code = 206
        else:
            start, end, code = 0, size - 1, 200
        headers["Content-Length"] = str(end - start + 1)

        def chunks():
            remaining = end - start + 1
            try:
                handle.seek(start)
                while remaining > 0:
                    data = handle.read(min(remaining, CHUNK))
                    if not data:
                        return
                    remaining -= len(data)
                    yield data
            finally:
                handle.close()

        return StreamingResponse(chunks(), status_code=code, media_type="application/vnd.noodlekb.pdf-bytes",
                                 headers=headers, background=BackgroundTask(handle.close))

    @routes.get("/sources/{file_id}/notes")
    def notes(file_id: str, actor: Annotated[Actor, Depends(require_actor)],
              revision_id: Annotated[str, Query(min_length=1, max_length=36)],
              view_id: Annotated[str, Query(min_length=1, max_length=36)]):
        with Session(app.state.service.engine) as session:
            return JSONResponse(associated_notes(session, actor, file_id, revision_id, view_id), headers=HEADERS)

    @routes.get("/notes/{note_id}/history")
    def note_history(note_id: str, actor: Annotated[Actor, Depends(require_actor)],
                     revision_id: Annotated[str, Query(min_length=1, max_length=36)],
                     view_id: Annotated[str, Query(min_length=1, max_length=36)],
                     offset: Annotated[int, Query(ge=0, le=10000)] = 0):
        with Session(app.state.service.engine) as session:
            note = session.get(Note, note_id)
            source = session.get(FileRevision, revision_id)
            view = session.get(ParsedView, view_id)
            if not note or not source or note.source_file_id != source.file_id or not view or view.revision_id != revision_id:
                raise missing()
            require_read(session, actor, note.source_file_id, revision_id, view_id)
            query = (select(NoteRevision.revision_id, NoteRevision.version, NoteRevision.title)
                     .where(NoteRevision.note_id == note_id, NoteRevision.source_revision_id == revision_id,
                            NoteRevision.source_view_id == view_id)
                     .order_by(NoteRevision.version.desc()).offset(offset).limit(50))
            return JSONResponse([dict(row) for row in session.execute(query).mappings()], headers=HEADERS)

    @routes.get("/notes/{note_id}/revisions/{note_revision_id}/image")
    def note_image(note_id: str, note_revision_id: str, actor: Annotated[Actor, Depends(require_actor)],
                   asset: Annotated[str, Query(min_length=1, max_length=170)]):
        match = ASSET.fullmatch(asset)
        if not match:
            raise missing()
        note = app.state.notes.read_note(note_id, note_revision_id, actor=actor)
        if asset not in set(_asset_links(note["markdown"])):
            raise missing()
        service = app.state.service
        relative = Path(note["relative_path"]).parent / asset
        try:
            check_unlinked_path(service.knowledge_root, relative)
            path = service.knowledge_root / relative
            status = path.lstat()
            if not stat.S_ISREG(status.st_mode) or status.st_nlink != 1 or status.st_size > 8_000_000:
                raise OSError("not a safe managed image")
            with path.open("rb") as stream:
                data = stream.read(8_000_001)
        except OSError:
            raise missing() from None
        identity = image_identity(data)
        if (identity["sha256"], identity["ext"]) != match.groups()[1:]:
            raise KnowledgeError("FIGURE_ASSET_CHANGED", "保存图片与固定引用不符。", 409)
        return Response(data, media_type=MIME[identity["ext"]], headers=HEADERS)

    app.include_router(routes)
