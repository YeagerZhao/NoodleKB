"""One request's authorized source/index snapshot; no model call holds a transaction.

Revocation and source updates apply to the next request. Current HTTP retrieval
keeps its existing live checks; only the lean evidence service uses this scope.
"""
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, field
import math
import re
from uuid import uuid4
from time import perf_counter

from sqlalchemy import Column, Float, MetaData, String, Table, bindparam, literal, select, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .access import OWNER
from .bm25 import score_bm25
from .bm25_retrieval import (_prepare_corpus, _ranked_candidates, _rows,
                            _snapshot_session, bilingual_expression)
from .errors import KnowledgeError
from .indexing import normalize_prefix
from .models import ChunkEmbedding, KnowledgeChunk, SourceFile
from .retrieval import _current_conditions, _joined_query
from .vector_types import PublicVector

_MATCHES = text("""
    SELECT doc.chunk_id
    FROM jsonb_to_recordset(:documents) AS doc(chunk_id text, lexical text)
    WHERE CAST(doc.lexical AS tsvector) @@ to_tsquery('simple'::regconfig, :expression)
""").bindparams(bindparam("documents", type_=JSONB))
@contextmanager
def _capture(service, capture_vectors):
    """Commit the entry snapshot before provider calls; lease only a connection."""
    if not capture_vectors:
        with _snapshot_session(service) as session:
            yield session, None
        return
    connection = service.engine.connect().execution_options(isolation_level="REPEATABLE READ")
    try:
        with connection.begin():
            with Session(connection) as session:
                yield session, connection
        connection.execution_options(isolation_level="AUTOCOMMIT")
    except BaseException:
        # The lease never reaches a caller on failed capture. Invalidation also
        # removes session-local tables instead of returning private state to pool.
        connection.invalidate()
        connection.close()
        raise



def _limit(value):
    if type(value) is not int or not 1 <= value <= 20:
        raise KnowledgeError("INVALID_RANGE", "候选数量须为1至20。", 422)


@dataclass
class RequestScope:
    service: object
    actor: object
    prefix: str | None
    rows: tuple
    frequencies: dict
    vectors: dict
    metadata: dict
    index_profile_hash: str
    embedding_profile_hash: str | None
    _read_cache: dict = field(default_factory=dict, repr=False)
    _vector_connection: object = field(default=None, init=False, repr=False)
    _vector_table: object = field(default=None, init=False, repr=False)
    timing: dict = field(default_factory=lambda: {"capture": {}, "vector": [], "lexical": [], "reads": {"requests": 0, "cache_hits": 0, "seconds": 0.0}}, repr=False)

    def __post_init__(self):
        # Private owned copies: callers never mutate the captured source records.
        self.rows = tuple(deepcopy(dict(row)) for row in self.rows)
        self.frequencies = deepcopy(self.frequencies)
        self.vectors = deepcopy(self.vectors)
        self.metadata = deepcopy(self.metadata)
        for meta in self.metadata.values():
            value = meta.get("last_sync_at")
            if hasattr(value, "isoformat"):
                meta["last_sync_at"] = value.isoformat()
        self._by_id = {row["chunk_id"]: row for row in self.rows}
        self._identities = frozenset((r["file_id"], r["revision_id"], r["view_id"]) for r in self.rows)
        self.eligible_files = len({r["file_id"] for r in self.rows})
        self.indexed_files = len({self._by_id[c]["file_id"] for c in self.vectors})
        self._source_metadata = {(r["file_id"], r["revision_id"], r["view_id"]):
                                 self.metadata[r["chunk_id"]] | {"title": r["title"]} for r in self.rows}

    @classmethod
    def from_service(cls, service, actor, prefix=None, need_vectors=True, need_lexical=True):
        started, marks = perf_counter(), {}
        prefix = normalize_prefix(prefix)
        profile_hash = service.index_profile.hash
        client = service.embedding_client if need_vectors else None
        vector_profile = client.config.profile_hash if client is not None else None
        if client is not None and client.config.chunk_profile != profile_hash:
            raise KnowledgeError("EMBEDDING_CONFIGURATION_CHANGED", "向量与切片配置不一致。", 409)
        conditions = _current_conditions(actor, prefix, None, profile_hash)
        vectors = {}
        try:
            # The same short REPEATABLE READ covers grants, text, lexemes and vectors.
            with _capture(service, vector_profile is not None) as (session, connection):
                stage = perf_counter()
                rows = _rows(session, conditions)
                marks["rows_seconds"] = perf_counter() - stage
                stage = perf_counter()
                corpus_marks = {}
                corpus = (_prepare_corpus(session, (service.engine, actor, prefix, None, profile_hash), rows, corpus_marks)
                          if need_lexical else None)
                marks["corpus"] = corpus_marks
                marks["corpus_prepare_seconds"] = perf_counter() - stage
                stage = perf_counter()
                meta_rows = session.execute(_joined_query(
                    KnowledgeChunk.chunk_id, SourceFile.relative_path, SourceFile.kind,
                    SourceFile.last_sync_at,
                ).where(*conditions)).mappings()
                metadata = {r["chunk_id"]: dict(r) for r in meta_rows}
                marks["metadata_seconds"] = perf_counter() - stage
                stage = perf_counter()
                if vector_profile is not None:
                    table = Table("noodle_vector_" + uuid4().hex, MetaData(),
                                  Column("chunk_id", String(36)), Column("embedding", PublicVector(1024)),
                                  prefixes=["TEMPORARY"], postgresql_on_commit="PRESERVE ROWS")
                    table.create(connection)
                    query = _joined_query(KnowledgeChunk.chunk_id, ChunkEmbedding.embedding).join(
                        ChunkEmbedding, ChunkEmbedding.chunk_id == KnowledgeChunk.chunk_id).where(
                            *conditions, ChunkEmbedding.embedding_profile_hash == vector_profile,
                            SourceFile.vector_view_id == KnowledgeChunk.view_id,
                            SourceFile.vector_profile_hash == vector_profile)
                    session.execute(table.insert().from_select(["chunk_id", "embedding"], query))
                    vectors = {cid: None for cid in session.scalars(select(table.c.chunk_id))}
                marks["vector_capture_seconds"] = perf_counter() - stage
                stage = perf_counter()
                # Copy ORM-independent data before the transaction closes.
                rows = tuple(dict(row) for row in rows)
                frequencies = corpus.term_frequencies if corpus is not None else {}
                marks["capture_copy_seconds"] = perf_counter() - stage
                stage = perf_counter()
                captured = cls(service, actor, prefix, rows, frequencies, vectors, metadata, profile_hash, vector_profile)
                captured._vector_connection = connection
                captured._vector_table = table if vector_profile is not None else None
                marks["scope_copy_seconds"] = perf_counter() - stage
        except SQLAlchemyError:
            raise KnowledgeError("SEARCH_SCOPE_UNAVAILABLE", "资料检索范围暂不可读取。", 503) from None
        marks.update(total_seconds=perf_counter()-started, chunk_count=len(rows),
                     vector_count=len(vectors), lexical_prepared=need_lexical, vector_snapshot="pg_temp" if vector_profile else "none")
        captured.timing["capture"] = marks
        return captured

    @property
    def source_metadata(self):
        return self._source_metadata

    def _candidate(self, candidate):
        result = dict(candidate) | deepcopy(self.metadata[candidate["chunk_id"]])
        result["title"] = self._by_id[candidate["chunk_id"]]["title"]
        result["index_profile_hash"] = self.index_profile_hash
        return result

    def lexical(self, query, translation=None, limit=20):
        started, marks = perf_counter(), {}
        _limit(limit)
        expression = bilingual_expression(query, translation)
        if not self.rows or not expression:
            return []
        documents = [{"chunk_id": r["chunk_id"], "lexical": r["stored_vector"]} for r in self.rows]
        marks["payload_build_seconds"] = perf_counter() - started
        stage = perf_counter()
        try:
            # PG still owns dictionary normalization and identifier phrase matching;
            # these statements contain only the frozen records, never live grants.
            with Session(self.service.engine) as session:
                compiled = session.scalar(text("SELECT CAST(to_tsquery('simple'::regconfig, :expression) AS text)"),
                                          {"expression": expression})
                matching = set(session.scalars(_MATCHES, {"documents": documents, "expression": expression}))
        except SQLAlchemyError:
            raise KnowledgeError("LEXICAL_INDEX_UNAVAILABLE", "词法索引暂不可用。", 503) from None
        marks["database_seconds"] = perf_counter() - stage
        stage = perf_counter()
        terms = tuple(dict.fromkeys(re.findall(r"'([^']+)'", compiled)))
        scores, _ = score_bm25(self.frequencies, terms)
        if not matching <= scores.keys():
            raise KnowledgeError("INDEX_EVIDENCE_MISMATCH", "检索证据与固定原文不一致。", 409)
        ranked = _ranked_candidates(self.rows, {c: scores[c] for c in matching}, limit)
        result = [self._candidate(candidate) for candidate in ranked]
        marks.update(rank_seconds=perf_counter()-stage, total_seconds=perf_counter()-started,
                     match_count=len(matching), returned=len(result))
        self.timing["lexical"].append(marks)
        return result

    def vector(self, query_vector, limit=20):
        started, marks = perf_counter(), {}
        _limit(limit)
        try:
            values = [float(v) for v in query_vector]
            valid = (len(values) == 1024 and all(math.isfinite(v) for v in values)
                     and math.hypot(*values) > 0)
        except (TypeError, ValueError, OverflowError):
            valid = False
        if not valid:
            raise KnowledgeError("EMBEDDING_INVALID_VECTOR", "查询向量维度或内容无效。", 503)
        if not self.vectors:
            return []
        if self._vector_connection is None:
            raise KnowledgeError("SEARCH_SCOPE_CLOSED", "本次检索范围已关闭。", 503)
        table = self._vector_table
        distance = table.c.embedding.op("OPERATOR(public.<=>)", return_type=Float)(
            literal(values, type_=PublicVector(1024))).label("distance")
        statement = select(table.c.chunk_id, distance).order_by(distance, table.c.chunk_id).limit(limit)
        marks["payload_build_seconds"] = perf_counter() - started
        stage = perf_counter()
        try:
            ranked = self._vector_connection.execute(statement).all()
        except SQLAlchemyError:
            raise KnowledgeError("VECTOR_INDEX_UNAVAILABLE", "向量索引暂不可用。", 503) from None
        marks["database_seconds"] = perf_counter() - stage
        stage = perf_counter()
        fields = ("chunk_id", "file_id", "revision_id", "view_id", "text", "locator", "section_path")
        result = [self._candidate({k: self._by_id[cid][k] for k in fields} | {"score": 1.0-float(distance)})
                  for cid, distance in ranked]
        marks.update(candidate_seconds=perf_counter()-stage, total_seconds=perf_counter()-started,
                     vectors_transferred=0, query_dimensions=len(values), returned=len(result))
        self.timing["vector"].append(marks)
        return result

    def close(self):
        """Drop the private snapshot before returning this leased connection."""
        connection, self._vector_connection = self._vector_connection, None
        if connection is None:
            return
        try:
            self._vector_table.drop(connection, checkfirst=False)
        except SQLAlchemyError:
            connection.invalidate()
        finally:
            connection.close()

    def read_revision(self, file_id, revision_id=None, line_start=None, line_end=None,
                      view_id=None, page=None, *, actor=None):
        identity = (file_id, revision_id, view_id)
        if identity not in self._identities:
            raise KnowledgeError("FILE_NOT_FOUND", "找不到本次获授权的资料或版本。", 404)
        args = {"file_id": file_id, "revision_id": revision_id, "view_id": view_id}
        args.update({k: v for k, v in (("line_start", line_start), ("line_end", line_end), ("page", page))
                     if v is not None})
        key = tuple(sorted(args.items()))
        self.timing["reads"]["requests"] += 1
        if key not in self._read_cache:
            stage = perf_counter()
            # A captured triple is the only authority here. The underlying reader
            # still checks source identity and snapshot bytes, but not live grants.
            try:
                self._read_cache[key] = self.service.read_revision(**args, actor=OWNER)
            except KnowledgeError as error:
                if error.code == "SERVICE_NOT_READY":
                    raise KnowledgeError("SERVICE_NOT_READY", "资料服务暂不可用。", 503) from None
                raise KnowledgeError("EVIDENCE_UNAVAILABLE", "检索证据暂不可读取。", 503) from None
            self.timing["reads"]["seconds"] += perf_counter() - stage
        else:
            self.timing["reads"]["cache_hits"] += 1
        return deepcopy(self._read_cache[key])
