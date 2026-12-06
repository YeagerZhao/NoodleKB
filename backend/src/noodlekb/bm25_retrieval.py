"""Local BM25 candidates from one current, permission-filtered corpus snapshot."""

import hashlib
import json
import re
from contextlib import contextmanager
from time import perf_counter
from dataclasses import dataclass

from sqlalchemy import Text, bindparam, cast, func, literal, select, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .bm25 import effective_frequencies, score_bm25
from .errors import KnowledgeError
from .indexing import SIMPLE_CONFIG, normalize_prefix
from .lexical import lexical_tokens
from .models import KnowledgeChunk, ParsedView, SourceFile

_CANDIDATE_FIELDS = ("chunk_id", "file_id", "revision_id", "view_id", "text", "locator", "section_path")
_TERM_STREAM = text("""
    SELECT doc.chunk_id,
           (
               SELECT jsonb_object_agg(term, frequency)
               FROM (
                   SELECT term, count(*) AS frequency
                   FROM ts_debug('simple'::regconfig, doc.input) AS debug
                   CROSS JOIN LATERAL unnest(debug.lexemes) AS lexemes(term)
                   GROUP BY term
               ) AS counts
           ) AS stream,
           (
               SELECT jsonb_object_agg(lexeme, positions)
               FROM unnest(CAST(doc.stored_vector AS tsvector))
           ) AS positions,
           to_tsvector('simple'::regconfig, doc.input) = CAST(doc.stored_vector AS tsvector) AS exact_vector
    FROM jsonb_to_recordset(:documents)
         AS doc(chunk_id text, input text, stored_vector text)
""").bindparams(bindparam("documents", type_=JSONB))


@dataclass(frozen=True)
class _PreparedCorpus:
    scope: tuple
    fingerprint: str
    term_frequencies: dict


# One most recent pool bounds retained private text-derived data. A new query
# always reads current legal rows before this preparation can be reused.
_cached_corpus = None


def bilingual_expression(query, translation=None):
    """Original normalized terms first, then distinct translated terms, 64 total."""
    terms = lexical_tokens(query)
    if translation is not None:
        terms.extend(lexical_tokens(translation))
    return " | ".join(list(dict.fromkeys(terms))[:64])


@contextmanager
def _snapshot_session(service):
    service._require_running()
    with service.engine.connect().execution_options(isolation_level="REPEATABLE READ") as connection:
        with Session(connection) as session:
            yield session


def _rows(session, conditions):
    from .retrieval import _joined_query

    return tuple(session.execute(_joined_query(
        KnowledgeChunk.chunk_id, SourceFile.file_id, KnowledgeChunk.revision_id,
        KnowledgeChunk.view_id, KnowledgeChunk.text, KnowledgeChunk.locator, KnowledgeChunk.section_path,
        SourceFile.path_key, KnowledgeChunk.ordinal, ParsedView.title,
        cast(KnowledgeChunk.lexical, Text).label("stored_vector"),
    ).where(*conditions).order_by(SourceFile.path_key, KnowledgeChunk.ordinal, KnowledgeChunk.chunk_id)).mappings())


def _fingerprint(rows):
    payload = json.dumps([dict(row) for row in rows], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _index_mismatch():
    return KnowledgeError("INDEX_EVIDENCE_MISMATCH", "检索证据与固定原文不一致。", 409)


def _prepare_corpus(session, scope, rows, timing=None):
    global _cached_corpus
    marks = timing if timing is not None else {}
    stage = perf_counter()
    fingerprint = _fingerprint(rows)
    marks["fingerprint_seconds"] = perf_counter()-stage
    cached = _cached_corpus
    if cached is not None and cached.scope == scope and cached.fingerprint == fingerprint:
        marks.update(cache_hit=True, tokenization_seconds=0.0, term_stream_seconds=0.0)
        return cached
    marks["cache_hit"] = False
    stage = perf_counter()
    documents = [
        {"chunk_id": row["chunk_id"], "stored_vector": row["stored_vector"],
         "input": " ".join(lexical_tokens("\n".join([row["title"], *row["section_path"], row["text"]])))}
        for row in rows
    ]
    marks["tokenization_seconds"] = perf_counter()-stage
    stage = perf_counter()
    frequencies = {}
    for stream in session.execute(_TERM_STREAM, {"documents": documents}):
        if not stream.exact_vector:
            raise _index_mismatch()
        try:
            frequencies[stream.chunk_id] = effective_frequencies(stream.stream or {}, stream.positions or {})
        except ValueError:
            raise _index_mismatch() from None
    if set(frequencies) != {row["chunk_id"] for row in rows}:
        raise _index_mismatch()
    marks["term_stream_seconds"] = perf_counter()-stage
    prepared = _PreparedCorpus(scope, fingerprint, frequencies)
    _cached_corpus = prepared
    return prepared


def _pg_query(session, expression, conditions):
    from .retrieval import _joined_query

    query = func.to_tsquery(SIMPLE_CONFIG, literal(expression))
    compiled = session.scalar(select(cast(query, Text)))
    # Inputs come from the restrictive shared lexer; the PG serialization
    # supplies final dictionary-normalized terms, including split identifiers.
    terms = tuple(dict.fromkeys(re.findall(r"'([^']+)'", compiled)))
    matching = set(session.scalars(_joined_query(KnowledgeChunk.chunk_id).where(
        *conditions, KnowledgeChunk.lexical.op("@@")(query),
    )))
    return terms, matching


def _ranked_candidates(rows, scores, top_k):
    # Rows already use PostgreSQL's path collation, then ordinal/chunk_id.
    # Python's stable sort preserves that order for equal BM25 scores.
    ranked = sorted((row for row in rows if row["chunk_id"] in scores),
                    key=lambda row: scores[row["chunk_id"]], reverse=True)
    return [{field: row[field] for field in _CANDIDATE_FIELDS} | {"score": scores[row["chunk_id"]]}
            for row in ranked[:top_k]]


def bm25_candidates(service, query, prefix, kind, top_k, actor, *, translation=None):
    """Same candidate contract as lexical search; optional translation stays local.

    The short repeatable-read transaction covers all authorized rows, true
    frequencies and the OR match set. No model/network call occurs here.
    Search's existing pinned reads and final visibility check still apply.
    """
    from .retrieval import _current_conditions

    expression = bilingual_expression(query, translation)
    if not expression:
        return []
    prefix = normalize_prefix(prefix)
    if kind is not None and kind not in {"MARKDOWN", "PDF"}:
        raise KnowledgeError("INVALID_FILTER", "kind 仅支持 MARKDOWN 或 PDF。", 422)
    scope = (service.engine, actor, prefix, kind, service.index_profile.hash)
    conditions = _current_conditions(actor, prefix, kind, scope[-1])
    try:
        with _snapshot_session(service) as session:
            rows = _rows(session, conditions)
            corpus = _prepare_corpus(session, scope, rows)
            terms, matching = _pg_query(session, expression, conditions)
    except SQLAlchemyError:
        # Driver exceptions can include the full document-stream bind values.
        # HTTP logs must receive only this sanitized domain error.
        raise KnowledgeError("LEXICAL_INDEX_UNAVAILABLE", "词法索引暂不可用。", 503) from None
    scores, _ = score_bm25(corpus.term_frequencies, terms)
    if not matching <= scores.keys():
        raise _index_mismatch()
    # PG may expand a final identifier into a phrase (foo_bar -> foo <-> bar).
    # Preserve its existing admission predicate; BM25 only orders admitted rows.
    return _ranked_candidates(rows, {cid: scores[cid] for cid in matching}, top_k)
