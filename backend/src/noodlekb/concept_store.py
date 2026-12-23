"""A project's vocabulary is the union of its currently readable revision records."""
from hashlib import sha256
import logging
from uuid import uuid4

from sqlalchemy import Column, DateTime, ForeignKey, String, Table, cast, exists, select
from sqlalchemy.dialects.postgresql import JSONB, JSONPATH

from .concept_match import match_concept, normalize_name
from .errors import KnowledgeError
from .generation_models import GenerationJob
from .models import Base, SourceFile
from .note_models import ACTIVE_OPERATION_STATES, Note, NoteOperation, NoteRevision
from .project_scope import projects, within


# Keep labels, support and aliases with their claiming revision. No global
# dictionary can outlive an access change or accidentally mix two projects.
sets = Table("note_concept_sets", Base.metadata,
    Column("project_id", String(36), ForeignKey("projects.id"), primary_key=True),
    Column("revision_id", String(36), ForeignKey("note_revisions.revision_id"), primary_key=True),
    Column("items", JSONB, nullable=False),
    Column("method", String(20), nullable=False),
    Column("usage", JSONB, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)


def _ready(service, session, source, revision):
    from .navigation import _current_view
    return (source and not source.withdrawn_at and not source.observation_error
            and revision.source_revision_id == source.observed_revision_id
            and revision.source_view_id == _current_view(service, session, source))


def _incomplete_generation():
    # Only missing bodies count. A coverage hint or a visual warning is not a
    # missing chapter. Test the receipts in PostgreSQL without loading drafts.
    progress = GenerationJob.progress
    return (progress.path_exists(cast("$.section_failures[*].atom_keys[*]", JSONPATH))
            | progress.path_exists(cast("$.atomic_write_receipts.*[*].fallback_block_keys[*]", JSONPATH)))


def incomplete_revisions(session, revision_ids):
    """Also guard projections created before the body completeness check."""
    revision = NoteOperation.result["revision_id"].astext
    return set(session.scalars(select(revision)
        .join(GenerationJob, NoteOperation.payload["generation_job_id"].astext == GenerationJob.job_id)
        .where(NoteOperation.state == "COMPLETED", revision.in_(revision_ids), _incomplete_generation())))


def check_member(service, session, project, note_id, revision_id):
    note = session.get(Note, note_id)
    if note and note.source_file_id and note.current_revision_id == revision_id:
        rev = session.get(NoteRevision, revision_id)
        source = session.get(SourceFile, note.source_file_id)
        if (source and within(source.relative_path, project["prefix"]) and _ready(service, session, source, rev)
                and session.scalar(select(NoteRevision.revision_id).where(
                    NoteRevision.note_id == note_id, NoteRevision.body_origin == "INTERNAL_GENERATED",
                    NoteRevision.source_revision_id == rev.source_revision_id,
                    NoteRevision.source_view_id == rev.source_view_id).limit(1))
                and not session.scalar(select(NoteOperation.operation_id).where(
                    NoteOperation.path_key == note.path_key,
                    NoteOperation.state.in_(ACTIVE_OPERATION_STATES)).limit(1))):
            if incomplete_revisions(session, [revision_id]):
                raise KnowledgeError("CONCEPT_INCOMPLETE_NOTE", "此版笔记有未完成的正文，暂不参与主题关联。", 409)
            return rev
    raise KnowledgeError("CONCEPT_SCOPE_CHANGED", "笔记、项目或原文版本已变化，请刷新图谱。", 409)


def supported_items(items):
    # Receipts are immutable. Do not let obsolete comparison-only evidence
    # teach an alias or qualify a note when the eligibility rules change.
    from .generation_topics import _INCIDENTAL
    return [item for item in items if any(
        s.get("anchor") and not _INCIDENTAL.search(s["anchor"]) for s in item["supports"])]


def active_rows(service, session, project):
    from .file_lifecycle import path_key
    rows = session.execute(select(sets.c.revision_id, sets.c["items"], NoteRevision, SourceFile)
        .select_from(sets)
        .join(NoteRevision, NoteRevision.revision_id == sets.c.revision_id)
        .join(Note, Note.current_revision_id == NoteRevision.revision_id)
        .join(SourceFile, SourceFile.file_id == Note.source_file_id)
        .where(sets.c.project_id == project["id"],
               SourceFile.path_key.startswith(path_key(project["prefix"]) + "/", autoescape=True),
               ~exists().where(NoteOperation.path_key == Note.path_key,
                               NoteOperation.state.in_(ACTIVE_OPERATION_STATES)).correlate(Note))
        .order_by(sets.c.created_at, sets.c.revision_id))
    active = {rev_id: supported_items(items) for rev_id, items, rev, source in rows
              if _ready(service, session, source, rev)}
    for revision_id in incomplete_revisions(session, list(active)) if active else ():
        active.pop(revision_id)
    return active


def catalog(rows):
    """Derive names only from visible records, retaining stable IDs across renames."""
    by_id = {}
    for items in rows.values():
        for item in items:
            known = by_id.setdefault(item["id"], dict(id=item["id"], name=item["name"],
                                                       aliases=[], definition=item["definition"]))
            for name in [item["name"], *item["aliases"]]:
                if name != known["name"] and name not in known["aliases"]:
                    known["aliases"].append(name)
    return list(by_id.values())


def saved(session, project_id, revision_id):
    return session.execute(select(sets).where(sets.c.project_id == project_id,
                                             sets.c.revision_id == revision_id)).mappings().first()


def store(service, session, project, rev, candidates, method, usage=None):
    # All callers hold FileService's single writer lock. Read the current
    # catalog inside this transaction, including concurrent batch completions.
    prior = saved(session, project["id"], rev.revision_id)
    if prior and prior["method"] != "edited":
        return prior["items"]
    existing = catalog(active_rows(service, session, project))
    items = {}
    for candidate in candidates:
        if not candidate.get("supports") or not normalize_name(candidate["name"]):
            continue
        cid = candidate.get("id") or match_concept(candidate, existing)
        if not cid:
            cid = str(uuid4())
            existing.append(dict(candidate, id=cid))
        if cid in items:
            items[cid]["supports"].extend(s for s in candidate["supports"] if s not in items[cid]["supports"])
        else:
            items[cid] = dict(candidate, id=cid)
    values = dict(method=method, items=list(items.values()), usage=usage if usage is not None else {})
    if prior:
        session.execute(sets.update().where(sets.c.project_id == project["id"],
            sets.c.revision_id == rev.revision_id).values(**values))
    else:
        session.execute(sets.insert().values(project_id=project["id"], revision_id=rev.revision_id, **values))
    return values["items"]


def job_candidates(session, job_id):
    return session.scalar(select(GenerationJob.progress["topic_candidates"]).where(
        GenerationJob.job_id == job_id, ~_incomplete_generation()))


def published(service, payload, result, previous_id, markdown):
    """Best effort after COMMIT, still under the normal publication lock. Never send data."""
    if not payload.get("source_file_id") or not (previous_id or payload.get("generation_job_id")):
        return
    try:
        with service._write_transaction() as session:
            source = session.get(SourceFile, payload["source_file_id"])
            project = next((p for p in session.execute(select(projects)).mappings()
                            if within(source.relative_path, p["prefix"])), None)
            if not project:
                return
            rev = session.get(NoteRevision, result["revision_id"])
            if not _ready(service, session, source, rev):
                return
            if job_id := payload.get("generation_job_id"):
                proposals = job_candidates(session, job_id)
                if proposals is not None:
                    store(service, session, project, rev, bind_paragraphs(proposals, markdown), "planning")
            elif previous_id:
                previous = saved(session, project["id"], previous_id)
                old = session.get(NoteRevision, previous_id)
                if not previous or (old.source_revision_id, old.source_view_id) != (
                        rev.source_revision_id, rev.source_view_id):
                    return
                # Carry only verbatim unchanged evidence. A revision without a
                # manifest must not inherit stale positions just by ordinal.
                kept = []
                digests = paragraph_digests(markdown)
                for item in previous["items"]:
                    supports = [s for s in item["supports"] if s.get("anchor") and s["anchor"] in markdown
                                and s.get("paragraph_digest") in digests]
                    if supports:
                        kept.append(dict(item, supports=supports))
                store(service, session, project, rev, kept, "edited")
    except Exception as exc:
        logging.getLogger(__name__).warning("Concept projection skipped (%s)", type(exc).__name__)


def paragraph_digests(markdown):
    return {sha256(p.strip().encode()).hexdigest() for p in markdown.split("\n\n") if p.strip()}


def bind_paragraphs(items, markdown):
    # Host candidates can precede the final figure and reading export.
    # Only anchors still present in the published text can support membership.
    paragraphs = [p.strip() for p in markdown.split("\n\n") if p.strip()]
    bound = []
    for item in items:
        supports = []
        for support in item["supports"]:
            anchor = support.get("anchor")
            if not anchor:
                continue
            matches = [p for p in paragraphs if anchor in p]
            if not matches:
                continue
            support = dict(support)
            if len(matches) == 1:
                support["paragraph_digest"] = sha256(matches[0].encode()).hexdigest()
            else:
                support.pop("paragraph_digest", None)
            supports.append(support)
        if supports:
            bound.append(dict(item, supports=supports))
    return bound
