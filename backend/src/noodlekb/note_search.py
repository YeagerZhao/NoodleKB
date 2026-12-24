"""Local discovery of managed notes, never a second source of factual evidence."""
from sqlalchemy import and_, delete, exists, func, select
from sqlalchemy.orm import Session

from .chunking import chunk_markdown
from .errors import KnowledgeError
from .indexing import SIMPLE_CONFIG, normalize_prefix, prefix_filter
from .lexical import lexical_tokens, query_expression
from .access import grant_conditions
from .models import ClientGrant, FileRevision, ParsedView, ReadClient, SourceFile
from .note_contracts import require_owner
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


def _available():
    return ~exists().where(NoteOperation.path_key == Note.path_key,
                           NoteOperation.state.in_(ACTIVE_OPERATION_STATES)).correlate(Note)


def find_standalone_notes(service, actor, query="", *, offset=0, history_of=None):
    """Personal workspace only. No material scope, evidence or inherited grants."""
    require_owner(actor)
    service._require_running()
    stmt = select(Note.note_id, Note.relative_path, NoteRevision.title, NoteRevision.revision_id,
                  NoteRevision.version).select_from(Note).join(NoteRevision, Note.note_id == NoteRevision.note_id).where(
        Note.source_file_id.is_(None), NoteRevision.source_revision_id.is_(None),
        NoteRevision.source_view_id.is_(None), NoteRevision.source_scope.is_(None),
    )
    if history_of is not None:
        if query:
            raise KnowledgeError("INVALID_QUERY", "历史列表不支持正文搜索。", 422)
        stmt = stmt.where(Note.note_id == history_of).order_by(NoteRevision.version.desc())
    else:
        stmt = stmt.where(Note.current_revision_id == NoteRevision.revision_id, _available())
        if query.strip():
            matches = NoteRevision.title.icontains(query.strip(), autoescape=True)
            if expression := query_expression(query):
                matches |= exists().where(
                    NoteSearchChunk.note_revision_id == NoteRevision.revision_id,
                    NoteSearchChunk.lexical.op("@@")(func.to_tsquery(SIMPLE_CONFIG, expression)),
                ).correlate(NoteRevision)
            stmt = stmt.where(matches)
        stmt = stmt.order_by(Note.updated_at.desc(), Note.note_id)
    with Session(service.engine) as session:
        rows = session.execute(stmt.offset(offset).limit(31)).mappings().all()
    return {"results": [dict(row, note_kind="STANDALONE") for row in rows[:30]], "has_more": len(rows) > 30}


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
    # Rank existing authorized candidates only. Frequent OR terms can otherwise
    # hide the exact phrase when we keep one excerpt per note.
    phrase = func.coalesce(NoteSearchChunk.text.icontains(query.strip(), autoescape=True), False)
    score = func.coalesce(func.ts_rank_cd(NoteSearchChunk.lexical, tsquery), 0.0)
    conditions = [
        *_scope_conditions(actor), SourceFile.withdrawn_at.is_(None),
        SourceFile.observation_error.is_(None),
        _available(),
    ]
    if prefix:
        conditions.append(prefix_filter(prefix))
    if not actor.is_owner:
        conditions.append(exists().where(
            ReadClient.client_id == actor.client_id, ReadClient.enabled.is_(True), *grant_conditions(actor),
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
        title_match.label("title_match"), phrase.label("phrase"), score.label("score"), Note.updated_at,
        func.row_number().over(
            partition_by=Note.note_id, order_by=(phrase.desc(), score.desc(), NoteSearchChunk.ordinal)).label("rank"),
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
            ranked.c.rank == 1).order_by(ranked.c.source_stale, ranked.c.title_match.desc(), ranked.c.phrase.desc(),
                                         ranked.c.score.desc(), ranked.c.updated_at.desc(), ranked.c.note_id).limit(30)).mappings()
        result = [dict(row) for row in rows]
    check_retrieval_scope(service, actor, need_index=False)
    return result
