"""Local navigation from published notes, with separate shared and project views."""
from collections import defaultdict
from hashlib import sha256
import logging
from pathlib import PurePosixPath
import re
from typing import Annotated
import unicodedata

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, exists, select
import yaml

from . import note_topics
from .access import Actor, OWNER
from .errors import KnowledgeError
from .generation_reading_export import FENCE
from .models import ClientGrant, FileRevision, ParsedView, ReadClient, SourceFile
from .navigation_store import edges, nodes
from .note_models import ACTIVE_OPERATION_STATES, Note, NoteOperation, NoteRevision
from .workbench_reading import HEADERS


_HEADER = re.compile(r"\A\ufeff?---[ \t]*\r?\n(.*?)^---[ \t]*(?:\r?\n|\Z)", re.S | re.M)
_LINK = re.compile(r"(?<![!\\])\[\[([^\[\]\n]{1,4096})\]\]")


def normalize_label(value):
    return " ".join(unicodedata.normalize("NFKC", value).split())


def parse_topics(markdown: str) -> tuple[str, ...]:
    """Read only an explicit sequence of scalars. Never construct YAML objects."""
    header = _HEADER.match(markdown[:16384])
    if not header:
        return ()
    try:
        root = yaml.compose(header[1], Loader=yaml.BaseLoader)
    except (yaml.YAMLError, RecursionError):
        return ()
    if not isinstance(root, yaml.MappingNode):
        return ()
    fields = [value for key, value in root.value if key.value == "topics"]
    if len(fields) != 1 or not isinstance(fields[0], yaml.SequenceNode):
        return ()
    unique = {}
    for item in fields[0].value:
        if isinstance(item, yaml.ScalarNode):
            tag = normalize_label(item.value)
            if 0 < len(tag) <= 128 and tag.isprintable():
                unique.setdefault(tag.casefold(), tag)
    return tuple(unique.values())


def _links(markdown):
    body = _HEADER.sub("", markdown, count=1)
    fence = None
    for line in body.splitlines():
        marker = FENCE.match(line)
        if marker:
            run = marker[1]
            if fence is None:
                fence = run
            elif run[0] == fence[0] and len(run) >= len(fence) and not line[marker.end():].strip():
                fence = None
        elif fence is None and not line.startswith(("    ", "\t")):
            for match in _LINK.finditer(re.sub(r"`+[^`]*`+", "", line)):
                target = normalize_label(match[1].split("|", 1)[0].split("#", 1)[0]).casefold()
                if target:
                    yield target


def _heads(session, *, file_ids=None):
    """Only source-bound published heads with a verified, unbroken binding."""
    statement = select(Note, NoteRevision).join(
        NoteRevision, and_(Note.current_revision_id == NoteRevision.revision_id,
                           Note.note_id == NoteRevision.note_id),
    ).join(SourceFile, SourceFile.file_id == Note.source_file_id).join(
        FileRevision, and_(FileRevision.file_id == Note.source_file_id,
                           FileRevision.revision_id == NoteRevision.source_revision_id),
    ).join(ParsedView, and_(ParsedView.view_id == NoteRevision.source_view_id,
                           ParsedView.revision_id == FileRevision.revision_id)).where(
        (SourceFile.visibility == "SHARED" if file_ids is None else SourceFile.file_id.in_(file_ids)),
        SourceFile.withdrawn_at.is_(None), SourceFile.observation_error.is_(None), ParsedView.status == "PARSED",
        ~exists().where(NoteOperation.path_key == Note.path_key,
                        NoteOperation.state.in_(ACTIVE_OPERATION_STATES)).correlate(Note),
    ).order_by(Note.relative_path)
    return {"note:" + note.note_id: (note, revision) for note, revision in session.execute(statement)}


def reading_title(revision, markdown):
    """Generated jobs may be named after a slide instead of the finished article."""
    if revision.body_origin in {"INTERNAL_GENERATED", "USER_EDITED"}:
        first = markdown.lstrip("\ufeff \t\r\n").partition("\n")[0].strip()
        if first.startswith("# ") and 0 < len(first[2:].strip()) <= 256:
            return first[2:].strip()
    return revision.title


def _generated_bindings(session, heads):
    # An edit replaces the manifest, but not the note's history. Never transfer
    # the attribution to a different source revision or parsed view.
    if not heads:
        return {}
    rows = session.execute(select(
        NoteRevision.note_id, NoteRevision.source_revision_id, NoteRevision.source_view_id,
        FileRevision.content_sha256,
    ).join(FileRevision, FileRevision.revision_id == NoteRevision.source_revision_id).where(
        NoteRevision.note_id.in_([note.note_id for note, _ in heads.values()]),
        NoteRevision.body_origin == "INTERNAL_GENERATED",
        NoteRevision.assembly_manifest.is_not(None),
    ))
    return {(note_id, revision_id, view_id): digest for note_id, revision_id, view_id, digest in rows}


def _project(service, session, sources, heads, rebuild, *, private=False, project_id=None):
    # Cache only immutable note extractions. Re-resolve links against today's
    # shared targets when any head, path or membership changes.
    previous = {} if private else dict(session.execute(select(nodes.c.node_id, nodes.c.data)).all())
    generated = _generated_bindings(session, heads) if private else {}
    assigned = {}
    planned = set()
    incomplete = set()
    if generated:
        from .concept_store import incomplete_revisions, sets, supported_items
        from .generation_models import GenerationJob
        revision_ids = [rev.revision_id for _, rev in heads.values()]
        incomplete = incomplete_revisions(session, revision_ids)
        planned = set(session.scalars(select(NoteOperation.result["revision_id"].astext)
            .join(GenerationJob, NoteOperation.payload["generation_job_id"].astext == GenerationJob.job_id)
            .where(NoteOperation.note_id.in_([note.note_id for note, _ in heads.values()]),
                   NoteOperation.state == "COMPLETED", GenerationJob.input["topic_policy"].astext.is_not(None))))
        assigned = {row.revision_id: row for row in session.execute(select(sets).where(
            *([sets.c.project_id == project_id] if project_id else []),
            sets.c.revision_id.in_(revision_ids))).mappings()}
    records = {"source:" + key: {"revision_id": file.observed_revision_id} for key, file in sources.items()}
    names = defaultdict(set)
    for key, (note, revision) in heads.items():
        data = previous.get(key, {})
        if rebuild or data.get("revision_id") != revision.revision_id:
            text = service._snapshot_bytes(revision).decode("utf-8")
            data = {"revision_id": revision.revision_id, "topics": [] if private else list(parse_topics(text)),
                    "links": sorted(set(_links(text)))}
            digest = generated.get((note.note_id, revision.source_revision_id, revision.source_view_id))
            if digest:
                data["reading_title"] = reading_title(revision, text)
            if (digest and revision.revision_id not in incomplete
                    and revision.source_revision_id == sources[note.source_file_id].observed_revision_id):
                try:
                    row = assigned.get(revision.revision_id)
                    data["can_extract_topics"] = row is None or row.method == "edited"
                    # Only legacy notes without a record use the old local hints.
                    # An explicit empty extraction must remain empty.
                    if row:
                        data["concepts"] = {item["id"]: item["name"] for item in supported_items(row["items"])}
                        data["concept_time"] = row["created_at"]
                    elif revision.revision_id not in planned:
                        data["concepts"] = dict(note_topics.extract_topics(
                            revision.title, text, revision.assembly_manifest))
                    data["source_digest"] = digest
                except Exception as error:
                    # Optional enrichment must not break navigation or reveal private text.
                    logging.getLogger(__name__).warning("Note topics unavailable (%s)", type(error).__name__)
        records[key] = data | {"path": note.relative_path}
        path = PurePosixPath(note.relative_path)
        for alias in (revision.title, path.name, path.stem, str(path), str(path.with_suffix(""))):
            names[normalize_label(alias).casefold()].add(key)
    if not rebuild and records == {key: row for key, row in previous.items() if not key.startswith("topic:")}:
        return

    relations = []
    for key, (note, revision) in heads.items():
        relations.append(dict(origin=key, target="source:" + note.source_file_id, relation="source", data={
            "note_revision_id": revision.revision_id, "source_revision_id": revision.source_revision_id,
            "source_view_id": revision.source_view_id, "source_scope": revision.source_scope,
        }))
        for topic in records[key]["topics"]:
            target = "topic:" + sha256(topic.casefold().encode()).hexdigest()
            records[target] = {}
            # Keep spelling on the visible edge, not the first note across clients.
            relations.append(dict(origin=key, target=target, relation="topic", data={"label": topic}))
        resolved = defaultdict(int)
        for name in records[key]["links"]:
            if len(names[name]) == 1:
                target, = names[name]
                resolved[target] += 1
        for target, count in resolved.items():
            relations.append(dict(origin=key, target=target, relation="link", data={"count": count}))

    if private:
        return records, relations
    session.execute(nodes.delete())  # Cascades to edges in the same transaction.
    if records:
        session.execute(nodes.insert(), [dict(node_id=key, kind=key.split(":")[0], data=data)
                                         for key, data in records.items()])
    if relations:
        session.execute(edges.insert(), relations)


def _current_view(service, session, file):
    if file.status not in ("PARSED", "READY"):
        return None
    try:
        view = service._default_parsed_view(session, file.observed_revision_id, file.kind)
    except KnowledgeError as error:
        if error.code in ("PDF_NOT_READY", "VIEW_AMBIGUOUS"):
            return None
        raise
    return view.view_id if view.status == "PARSED" else None


def _evidence(file, revision_id, view_id):
    return {"file_id": file.file_id, "revision_id": revision_id, "view_id": view_id,
            "relative_path": file.relative_path, "kind": file.kind}


def _add_project_topics(records, heads, visible, output):
    # Count distinct visible source content, retaining all chapter notes as members.
    members = defaultdict(list)
    labels = {}
    # Use the earliest still-visible spelling. File renames cannot pick a new label.
    for key in sorted(heads, key=lambda k: (str(records[k].get("concept_time", "")), k)):
        note, revision = heads[key]
        source = visible.get("source:" + note.source_file_id, {}).get("evidence")
        if (key not in visible or not source or source["revision_id"] != revision.source_revision_id
                or source["view_id"] != revision.source_view_id):
            continue
        if records[key].get("can_extract_topics"):
            visible[key]["can_extract_topics"] = True
        for slug, title in records[key].get("concepts", {}).items():
            labels.setdefault(slug, title)
            members[slug].append((key, records[key]["source_digest"]))
    for slug, rows in sorted(members.items()):
        if len({digest for _, digest in rows}) < 2:
            continue
        target = "concept:" + slug
        visible[target] = dict(kind="topic", title=labels[slug])
        output.extend(dict(origin=key, target=target, relation="topic") for key, _ in rows)


def _visible(service, session, actor, sources, heads, *, projection=None):
    # Source nodes require access to today's view. A note can still be read
    # with its own historical grant after the source changes.
    grants = set()
    if not actor.is_owner:
        grants = set(session.execute(select(ClientGrant.file_id, ClientGrant.revision_id, ClientGrant.view_id)
            .join(ReadClient).where(ReadClient.client_id == actor.client_id, ReadClient.enabled.is_(True))))
    visible = {}
    for file in sources.values():
        view = _current_view(service, session, file)
        if projection and not view:
            visible["source:" + file.file_id] = dict(kind="source", title=file.relative_path, pending=True)
        if view and (actor.is_owner or (file.file_id, file.observed_revision_id, view) in grants):
            visible["source:" + file.file_id] = dict(kind="source", title=file.relative_path,
                evidence=_evidence(file, file.observed_revision_id, view))
    for key, (note, revision) in heads.items():
        file = sources[note.source_file_id]
        if not actor.is_owner and (file.file_id, revision.source_revision_id, revision.source_view_id) not in grants:
            continue
        evidence = _evidence(file, revision.source_revision_id, revision.source_view_id)
        title = projection[0][key].get("reading_title", revision.title) if projection else revision.title
        evidence.update(note_id=note.note_id, note_revision_id=revision.revision_id, title=title,
                        source_stale=revision.source_revision_id != file.observed_revision_id)
        visible[key] = dict(kind="note", title=title, evidence=evidence, unresolved=0)

    if projection:
        records, relations = projection
        link_rows = ((k, records[k]["links"]) for k in heads)
        edge_rows = ((r["origin"], r["target"], r["relation"], r["data"]) for r in relations)
    else:
        link_rows = session.execute(select(nodes.c.node_id, nodes.c.data["links"]).where(nodes.c.kind == "note"))
        edge_rows = session.execute(select(edges).order_by(edges.c.origin, edges.c.target))
    for key, links in link_rows:
        if key in visible:
            visible[key]["unresolved"] = len(links)
    output = []
    for origin, target, relation, data in edge_rows:
        if origin not in visible:
            continue
        if relation == "topic":
            topic = visible.setdefault(target, dict(kind="topic", title=data["label"], count=0))
            topic["count"] += 1
        if target not in visible:
            continue
        if relation == "link":
            visible[origin]["unresolved"] -= data["count"]
        edge = dict(origin=origin, target=target, relation=relation)
        if relation == "source":
            edge.update(data)
        output.append(edge)
    if projection:
        _add_project_topics(records, heads, visible, output)
    return {"nodes": [dict(id=key, **value) for key, value in visible.items()], "edges": output}


class Visibility(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    file_id: str = Field(min_length=1, max_length=36)
    revision_id: str = Field(min_length=1, max_length=36)
    shared: bool


def install_navigation(app, require_actor, require_owner):
    routes = APIRouter(prefix="/v1/workbench/navigation")

    @app.get("/v1/workbench/projects/{project_id}/graph", dependencies=[Depends(require_owner)])
    def project_graph(project_id: str):
        from .project_scope import get_project
        from .file_lifecycle import path_key

        service = app.state.service
        return personal_graph(service, path_key(get_project(service, project_id)["prefix"]), project_id)

    @app.get("/v1/workbench/library/graph", dependencies=[Depends(require_owner)])
    def library_graph():
        return personal_graph(app.state.service)

    def personal_graph(service, prefix=None, project_id=None):
        with service.job_transaction() as session:
            sources = {f.file_id: f for f in session.scalars(select(SourceFile).where(
                *([SourceFile.path_key.startswith(prefix + "/", autoescape=True)] if prefix else []),
                SourceFile.withdrawn_at.is_(None), SourceFile.observation_error.is_(None),
            ).order_by(SourceFile.path_key))}
            heads = _heads(session, file_ids=list(sources))
            projection = _project(service, session, sources, heads, True, private=True, project_id=project_id)
            return JSONResponse(_visible(service, session, OWNER, sources, heads, projection=projection), headers=HEADERS)

    def graph(actor, *, manage=False, rebuild=False, change=None):
        if manage and not actor.is_owner:
            raise KnowledgeError("OWNER_REQUIRED", "管理导航范围需要本人凭证。", 403)
        service = app.state.service
        with service.job_transaction() as session:
            if change:
                file = session.get(SourceFile, change.file_id)
                if not file or file.withdrawn_at or file.observed_revision_id != change.revision_id:
                    raise KnowledgeError("NAVIGATION_CHANGED", "资料已变化，请刷新导航。", 409)
                if change.shared:
                    if file.observation_error or not _current_view(service, session, file):
                        raise KnowledgeError("NAVIGATION_NOT_READY", "请先同步并解析原件。", 409)
                    app.state.access._confirm_source(session, file)
                file.visibility = "SHARED" if change.shared else "PRIVATE"
                session.flush()
            sources = {file.file_id: file for file in session.scalars(select(SourceFile).where(
                SourceFile.visibility == "SHARED", SourceFile.withdrawn_at.is_(None),
                SourceFile.observation_error.is_(None),
            ).order_by(SourceFile.relative_path))}
            heads = _heads(session)
            _project(service, session, sources, heads, rebuild)
            result = _visible(service, session, actor, sources, heads)
            if manage:
                titles = defaultdict(list)
                for file_id, title in session.execute(select(Note.source_file_id, NoteRevision.title)
                        .join(NoteRevision, Note.current_revision_id == NoteRevision.revision_id)
                        .where(Note.source_file_id.is_not(None)).order_by(Note.relative_path)):
                    titles[file_id].append(title)
                result["choices"] = [
                    dict(file_id=file.file_id, revision_id=file.observed_revision_id,
                         path=file.relative_path, shared=file.visibility == "SHARED", notes=titles[file.file_id])
                    for file in session.scalars(select(SourceFile).where(
                        SourceFile.withdrawn_at.is_(None), SourceFile.observed_revision_id.is_not(None),
                    ).order_by(SourceFile.relative_path))
                    if file.visibility == "SHARED" or (not file.observation_error and file.status in ("PARSED", "READY"))
                ]
        return JSONResponse(result, headers=HEADERS)

    @routes.get("")
    def read(actor: Annotated[Actor, Depends(require_actor)], manage: bool = False):
        return graph(actor, manage=manage)

    @routes.post("/rebuild", dependencies=[Depends(require_owner)])
    def rebuild():
        return graph(OWNER, rebuild=True)

    @routes.post("/visibility", dependencies=[Depends(require_owner)])
    def visibility(change: Visibility):
        return graph(OWNER, manage=True, change=change)

    app.include_router(routes)
