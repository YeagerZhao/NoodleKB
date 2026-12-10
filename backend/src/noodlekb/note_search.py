"""Local discovery of managed notes, never a second source of factual evidence."""
from sqlalchemy import and_, delete, exists, func, select
from sqlalchemy.orm import Session

from .chunking import chunk_markdown
from .errors import KnowledgeError
from .indexing import SIMPLE_CONFIG, normalize_prefix, prefix_filter
from .lexical import lexical_tokens, query_expression
from .models import ClientGrant, FileRevision, ParsedView, ReadClient, SourceFile
from .note_models import ACTIVE_OPERATION_STATES, Note, NoteOperation, NoteRevision, NoteSearchChunk
from .retrieval import _scope_conditions, check_retrieval_scope


def publish_note_chunks(session, revision, markdown, previous_revision_id):
    """Switch projection in the same transaction as the current note pointer."""
    if previous_revision_id:
        session.execute(delete(NoteSearchChunk).where(
            NoteSearchChunk.note_revision_id == previous_revision_id))
    for i, chunk in enumerate(chunk_markdown(markdown)):
        terms = " ".join(lexical_tokens(chunk.text))
        session.add(NoteSearchChunk(
            note_revision_id=revision.revision_id, ordinal=i, text=chunk.text,
            locator=chunk.locator, lexical=func.to_tsvector(SIMPLE_CONFIG, terms),
        ))


def find_notes(service, actor, query, *, prefix=None):
    service._require_running()
    if not isinstance(query, str) or not query.strip() or len(query) > 512:
        raise KnowledgeError("INVALID_QUERY", "请填写 1 至 512 字的检索词。", 422)
    prefix = normalize_prefix(prefix)
    check_retrieval_scope(service, actor, need_index=False)
    expression = query_expression(query)
    tsquery = func.to_tsquery(SIMPLE_CONFIG, expression)
    title_match = NoteRevision.title.icontains(query.strip(), autoescape=True)
    body_match = NoteSearchChunk.lexical.op("@@")(tsquery) if expression else False
    score = func.coalesce(func.ts_rank_cd(NoteSearchChunk.lexical, tsquery), 0.0)
    conditions = [
        *_scope_conditions(actor), SourceFile.withdrawn_at.is_(None),
        SourceFile.observation_error.is_(None),
        ~exists().where(NoteOperation.path_key == Note.path_key,
                        NoteOperation.state.in_(ACTIVE_OPERATION_STATES)).correlate(Note),
    ]
    if prefix:
        conditions.append(prefix_filter(prefix))
    if not actor.is_owner:
        conditions.append(exists().where(
            ReadClient.client_id == actor.client_id, ReadClient.enabled.is_(True),
            ClientGrant.client_id == ReadClient.client_id, ClientGrant.file_id == SourceFile.file_id,
            ClientGrant.revision_id == NoteRevision.source_revision_id,
            ClientGrant.view_id == NoteRevision.source_view_id,
        ).correlate(SourceFile, NoteRevision))
    ranked = select(
        Note.note_id, NoteRevision.revision_id.label("note_revision_id"),
        NoteRevision.title, SourceFile.relative_path, SourceFile.file_id,
        FileRevision.revision_id, ParsedView.view_id, SourceFile.kind,
        NoteSearchChunk.text, NoteSearchChunk.locator.label("note_locator"),
        and_(SourceFile.observed_revision_id.is_not(None),
             SourceFile.observed_revision_id != NoteRevision.source_revision_id).label("source_stale"),
        title_match.label("title_match"), score.label("score"), Note.updated_at,
        func.row_number().over(
            partition_by=Note.note_id, order_by=(score.desc(), NoteSearchChunk.ordinal)).label("rank"),
    ).select_from(Note).join(NoteRevision, Note.current_revision_id == NoteRevision.revision_id).join(
        SourceFile, SourceFile.file_id == Note.source_file_id).join(
        FileRevision, FileRevision.revision_id == NoteRevision.source_revision_id).join(
        ParsedView, ParsedView.view_id == NoteRevision.source_view_id).outerjoin(
        NoteSearchChunk, (NoteSearchChunk.note_revision_id == NoteRevision.revision_id) & body_match,
    ).where(*conditions, title_match | NoteSearchChunk.ordinal.is_not(None)).subquery()
    exposed = ("note_id", "note_revision_id", "title", "relative_path", "file_id",
               "revision_id", "view_id", "kind", "text", "note_locator", "source_stale")
    with Session(service.engine) as session:
        rows = session.execute(select(*(ranked.c[key] for key in exposed)).where(
            ranked.c.rank == 1).order_by(ranked.c.source_stale, ranked.c.title_match.desc(), ranked.c.score.desc(),
                                         ranked.c.updated_at.desc(), ranked.c.note_id).limit(30)).mappings()
        result = [dict(row) for row in rows]
    check_retrieval_scope(service, actor, need_index=False)
    return result
