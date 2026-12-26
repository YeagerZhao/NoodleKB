"""Owner's index of published source notes. No job drafts or model inputs."""
from fastapi import Depends, Query
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, defer

from .generation_models import AtomResult
from .models import SourceFile
from .navigation import normalize_label, parse_topics, reading_title
from .note_models import Note, NoteRevision


def _adoptions(session, revisions):
    # Headers and anchors only. Resolve titles by immutable result ID and digest.
    ids = {a["result_id"] for rev in revisions for a in rev.assembly_manifest["atoms"] if a.get("result_id")}
    titles = {}
    if ids:
        rows = session.execute(select(
            AtomResult.result_id, AtomResult.content_sha256, AtomResult.atom_key,
            AtomResult.body["title"].astext, AtomResult.job_id,
        ).where(AtomResult.result_id.in_(ids)))
        titles = {(rid, digest, key): (title, job) for rid, digest, key, title, job in rows}
    result = {}
    for rev in revisions:
        manifest = rev.assembly_manifest
        sections = {key: section["title"] for section in manifest.get("sections", [])
                    for key in section["atom_keys"]}
        atoms = []
        for pos, atom in enumerate(manifest["atoms"], start=1):
            key, digest, rid = atom["atom_key"], atom["result_sha256"], atom.get("result_id")
            title, job = titles.get((rid, digest, key), (None, None))
            atoms.append(dict(position=pos, atom_key=key, title=title, section=sections.get(key),
                              result_sha256=digest, result_id=rid, job_id=job,
                              evidence_ids=atom.get("evidence_ids", [])))
        result[rev.note_id] = dict(version=rev.version, note_revision_id=rev.revision_id,
                                   revision_id=rev.source_revision_id, view_id=rev.source_view_id,
                                   source_scope=rev.source_scope, atoms=atoms,
                                   delivery=manifest.get("delivery", {}).get("status", "complete"))
    return result


def catalog(service, *, title="", topic="", file_id=None, source_revision_id=None,
            stale=None, visibility=None, offset=0, limit=20, project_id=None):
    service._require_running()
    topic = normalize_label(topic).casefold()
    query = (select(Note, NoteRevision, SourceFile)
             .join(NoteRevision, NoteRevision.revision_id == Note.current_revision_id)
             .join(SourceFile, SourceFile.file_id == Note.source_file_id)
             .options(defer(NoteRevision.assembly_manifest))
             .where(SourceFile.withdrawn_at.is_(None)))
    if project_id:
        from .file_lifecycle import path_key
        from .project_scope import get_project
        prefix = path_key(get_project(service, project_id)["prefix"])
        query = query.where(SourceFile.path_key.startswith(prefix + "/", autoescape=True))
    if file_id:
        query = query.where(Note.source_file_id == file_id)
    if source_revision_id:
        query = query.where(NoteRevision.source_revision_id == source_revision_id)
    search = title.strip().casefold()
    if visibility:
        query = query.where(SourceFile.visibility == visibility)
    if stale is not None:
        changed = SourceFile.observed_revision_id.is_distinct_from(NoteRevision.source_revision_id)
        query = query.where(changed if stale else ~changed)
    query = query.order_by(Note.updated_at.desc(), Note.note_id)
    with Session(service.engine) as session:
        items = []
        # Topics belong to the published snapshot, never to a dirty working copy.
        # Bound decoding even when a filter matches no topics.
        rows = session.execute(query.offset(offset).limit(limit + 1)).all()
        for note, rev, source in rows[:limit]:
            markdown = service._snapshot_bytes(rev).decode("utf-8")
            name = reading_title(rev, markdown)
            if search and not any(search in value.casefold() for value in
                                  (name, rev.title, source.relative_path, note.relative_path)):
                continue
            topics = parse_topics(markdown)
            if topic and topic not in {t.casefold() for t in topics}:
                continue
            items.append(dict(note_id=note.note_id, note_revision_id=rev.revision_id, version=rev.version,
                              title=name, note_path=note.relative_path, note_kind="SOURCE_BOUND",
                              updated_at=note.updated_at.isoformat(),
                              body_origin=rev.body_origin, topics=topics, visibility=source.visibility,
                              file_id=source.file_id, relative_path=source.relative_path,
                              revision_id=rev.source_revision_id, view_id=rev.source_view_id,
                              source_scope=rev.source_scope, source_stale=source.observed_revision_id != rev.source_revision_id))
        if items:
            revisions = session.scalars(select(NoteRevision).where(
                NoteRevision.note_id.in_([item["note_id"] for item in items]),
                NoteRevision.assembly_manifest.is_not(None),
            ).distinct(NoteRevision.note_id).order_by(NoteRevision.note_id, NoteRevision.version.desc())).all()
            generated = _adoptions(session, revisions)
            for item in items:
                item["generation"] = generated.get(item["note_id"])
        return {"items": items, "next_offset": offset + limit if len(rows) > limit else None}


def install_catalog(app, require_owner):
    @app.get("/v1/workbench/note-catalog", dependencies=[Depends(require_owner)])
    def list_notes(project_id: str | None = Query(None, max_length=36), title: str = Query("", max_length=256), topic: str = Query("", max_length=256),
                   file_id: str | None = Query(None, max_length=36),
                   source_revision_id: str | None = Query(None, max_length=36),
                   stale: bool | None = None, visibility: str | None = Query(None, pattern="^(PRIVATE|SHARED)$"),
                   offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=50)):
        result = catalog(app.state.service, project_id=project_id, title=title, topic=topic, file_id=file_id,
                         source_revision_id=source_revision_id, visibility=visibility,
                         stale=stale, offset=offset, limit=limit)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})
