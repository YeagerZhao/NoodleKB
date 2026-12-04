"""Compare PostgreSQL positional ranking with BM25 on one authorized snapshot."""

import math
import re
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from time import perf_counter

from sqlalchemy import Text, bindparam, cast, func, literal, select, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from noodlekb.access import OWNER
from noodlekb.indexing import SIMPLE_CONFIG, normalize_prefix
from noodlekb.lexical import lexical_tokens, query_expression
from noodlekb.models import KnowledgeChunk, ParsedView, SourceFile
from noodlekb.retrieval import _current_conditions, _joined_query

K1 = 1.2
B = 0.75
# PG16 to_tsvector keeps at most MAXNUMPOS - 1 positions, even when the
# lexeme appears many more times. Folded positions may occur at 16383.
POSITION_COUNT_CAP = 255
POSITION_VALUE_CAP = 16383
CANDIDATE_FIELDS = ("chunk_id", "file_id", "revision_id", "view_id", "text", "locator", "section_path")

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
class CorpusSnapshot:
    scope: tuple
    rows: tuple
    term_frequencies: dict
    position_audit: dict

    @property
    def chunks(self):
        return [_candidate(row) for row in self.rows]


def inspect_terms(stream, positions):
    """Keep real frequencies for PG-admitted terms and count storage losses."""
    if positions.keys() - stream.keys():
        raise ValueError("PG text-search stream does not match the stored lexemes")
    counts = {term: stream[term] for term in positions}
    audit = Counter({
        "stream_occurrences": sum(stream.values()),
        "effective_occurrences": sum(counts.values()),
        "stored_positions": 0,
        "terms_dropped": len(stream.keys() - positions.keys()),
        "occurrences_dropped": sum(stream[term] for term in stream.keys() - positions.keys()),
        "positions_lost": 0,
        "position_count_cap_terms": 0,
        "position_value_cap_terms": 0,
        "other_position_loss_terms": 0,
    })
    for term, stored in positions.items():
        lost = counts[term] - len(stored)
        if lost < 0:
            raise ValueError("PG text-search stream does not match the stored frequency")
        audit["stored_positions"] += len(stored)
        audit["positions_lost"] += lost
        if lost:
            at_count_cap = len(stored) >= POSITION_COUNT_CAP
            at_value_cap = POSITION_VALUE_CAP in stored
            audit["position_count_cap_terms"] += at_count_cap
            audit["position_value_cap_terms"] += at_value_cap
            audit["other_position_loss_terms"] += not (at_count_cap or at_value_cap)
    return counts, audit


def score_bm25(documents, query_terms):
    """Okapi saturation with Lucene IDF and every authorized chunk in corpus statistics.

    IDF = log(1 + (N - df + .5) / (df + .5)).
    Each distinct query term contributes IDF * tf * (k1 + 1) /
    (tf + k1 * (1 - b + b * dl / avgdl)). Length is the sum of effective
    PG simple lexeme occurrences, including repeats and synthetic identifiers.
    """
    lengths = {chunk_id: sum(counts.values()) for chunk_id, counts in documents.items()}
    total = sum(lengths.values())
    n = len(lengths)
    average = total / n if n else 0.0
    frequency = {
        term: sum(term in counts for counts in documents.values())
        for term in dict.fromkeys(query_terms)
    }
    stats = {"document_count": n, "total_length": total, "average_length": average,
             "document_frequency": frequency, "k1": K1, "b": B, "idf": "lucene"}
    idf = {term: math.log1p((n - df + 0.5) / (df + 0.5)) for term, df in frequency.items() if df}
    scores = {}
    if average:
        for chunk_id, counts in documents.items():
            scale = K1 * (1 - B + B * lengths[chunk_id] / average)
            score = math.fsum(
                weight * counts[term] * (K1 + 1) / (counts[term] + scale)
                for term, weight in idf.items() if term in counts
            )
            if score > 0:
                scores[chunk_id] = score
    return scores, stats


@contextmanager
def _snapshot_session(service):
    service._require_running()
    with service.engine.connect().execution_options(isolation_level="REPEATABLE READ") as connection:
        with Session(connection) as session:
            yield session


def _scope(service, actor, prefix, kind):
    if kind is not None and kind not in {"MARKDOWN", "PDF"}:
        raise ValueError("Unsupported lexical corpus kind")
    return service.engine, actor, normalize_prefix(prefix), kind, service.index_profile.hash


def _rows(session, conditions):
    return tuple(session.execute(_joined_query(
        KnowledgeChunk.chunk_id, SourceFile.file_id, KnowledgeChunk.revision_id,
        KnowledgeChunk.view_id, KnowledgeChunk.text, KnowledgeChunk.locator, KnowledgeChunk.section_path,
        SourceFile.path_key, KnowledgeChunk.ordinal, ParsedView.title,
        cast(KnowledgeChunk.lexical, Text).label("stored_vector"),
    ).where(*conditions).order_by(SourceFile.path_key, KnowledgeChunk.ordinal, KnowledgeChunk.chunk_id)).mappings())


def _rebuild_terms(session, scope, rows):
    documents = (
        {"chunk_id": row["chunk_id"], "stored_vector": row["stored_vector"],
         "input": " ".join(lexical_tokens("\n".join([row["title"], *row["section_path"], row["text"]])))}
        for row in rows
    )
    frequencies = {}
    audit = inspect_terms({}, {})[1]
    for stream in session.execute(_TERM_STREAM, {"documents": list(documents)}):
        if not stream.exact_vector:
            raise ValueError("PG lexical index does not match the reconstructed document input")
        counts, losses = inspect_terms(stream.stream or {}, stream.positions or {})
        frequencies[stream.chunk_id] = counts
        audit.update(losses)
    if len(frequencies) != len(rows):
        raise ValueError("PG text-search stream did not include the entire authorized corpus")
    return CorpusSnapshot(scope, rows, frequencies, dict(audit))


def load_corpus(service, actor=OWNER, prefix=None, kind=None):
    """Load all currently published chunks visible within one evaluation scope."""
    scope = _scope(service, actor, prefix, kind)
    conditions = _current_conditions(*scope[1:])
    with _snapshot_session(service) as session:
        return _rebuild_terms(session, scope, _rows(session, conditions))


def _candidate(row, score=None):
    hit = {field: row[field] for field in CANDIDATE_FIELDS}
    if score is not None:
        hit["score"] = score
    return hit


def _pg_matches(session, expression, conditions):
    query = func.to_tsquery(SIMPLE_CONFIG, literal(expression))
    compiled = session.scalar(select(cast(query, Text)))
    # The restricted lexer cannot produce single quotes; quoted operands in
    # PG's canonical serialization are the final dictionary-normalized terms.
    terms = tuple(dict.fromkeys(re.findall(r"'([^']+)'", compiled)))
    rank = func.ts_rank_cd(KnowledgeChunk.lexical, query).label("score")
    rows = session.execute(_joined_query(KnowledgeChunk.chunk_id, rank).where(
        *conditions, KnowledgeChunk.lexical.op("@@")(query),
    ).order_by(rank.desc(), SourceFile.path_key, KnowledgeChunk.ordinal, KnowledgeChunk.chunk_id)).all()
    return terms, rows


def compare_lexical(service, query, actor=OWNER, prefix=None, kind=None, limit=20, *, corpus=None):
    """Return paired rankings only after verifying both complete match sets."""
    if not isinstance(query, str) or not query.strip() or len(query) > 512:
        raise ValueError("Invalid lexical comparison query")
    if type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError("Lexical comparison limit must be between 1 and 20")
    expression = query_expression(query)
    if not expression:
        raise ValueError("Lexical comparison query has no searchable terms")
    scope = _scope(service, actor, prefix, kind)
    if corpus is not None and corpus.scope != scope:
        raise ValueError("Corpus snapshot changed scope")
    conditions = _current_conditions(*scope[1:])
    with _snapshot_session(service) as session:
        started = perf_counter()
        rows = _rows(session, conditions)
        if corpus is None:
            corpus = _rebuild_terms(session, scope, rows)
        elif corpus.rows != rows:
            raise ValueError("Corpus snapshot changed; reload the authorized scope")
        corpus_ms = (perf_counter() - started) * 1000

        started = perf_counter()
        terms, pg = _pg_matches(session, expression, conditions)
        pg_ms = (perf_counter() - started) * 1000

    started = perf_counter()
    scores, stats = score_bm25(corpus.term_frequencies, terms)
    if scores.keys() != {row.chunk_id for row in pg}:
        raise ValueError("BM25 effective lexemes and PostgreSQL @@ produced different matching chunk sets")
    by_id = {row["chunk_id"]: row for row in rows}

    # Use PG's collation for tied paths by keeping its row order in this stable sort.
    ranked_ids = sorted((chunk_id for chunk_id in by_id if chunk_id in scores), key=scores.__getitem__, reverse=True)
    bm25 = [_candidate(by_id[chunk_id], scores[chunk_id]) for chunk_id in ranked_ids[:limit]]
    bm25_ms = (perf_counter() - started) * 1000
    return {
        "pg": [_candidate(by_id[row.chunk_id], float(row.score)) for row in pg if row.score > 0][:limit],
        "bm25": bm25,
        "matching_chunk_ids": sorted(scores),
        "corpus": stats | {"position_audit": corpus.position_audit},
        "timing_ms": {"corpus": corpus_ms, "pg_query": pg_ms, "bm25_scoring": bm25_ms},
    }
