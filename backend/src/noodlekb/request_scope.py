"""One request's authorized source/index snapshot; no model call holds a transaction.

Revocation and source updates apply to the next request. Current HTTP retrieval
keeps its existing live checks; only the lean evidence service uses this scope.
"""
from copy import deepcopy
from dataclasses import dataclass, field
import json
import math
import re

from sqlalchemy import bindparam, select, text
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

_MATCHES = text("""
    SELECT doc.chunk_id
    FROM jsonb_to_recordset(:documents) AS doc(chunk_id text, lexical text)
    WHERE CAST(doc.lexical AS tsvector) @@ to_tsquery('simple'::regconfig, :expression)
""").bindparams(bindparam("documents", type_=JSONB))
_COSINE = text("""
    SELECT doc.chunk_id,
           CAST(doc.embedding AS public.vector) OPERATOR(public.<=>)
           CAST(:query AS public.vector) AS distance
    FROM jsonb_to_recordset(:documents) AS doc(chunk_id text, embedding text)
    ORDER BY distance, doc.chunk_id
    LIMIT :limit
""").bindparams(bindparam("documents", type_=JSONB))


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

    @classmethod
    def from_service(cls, service, actor, prefix=None, need_vectors=True):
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
            with _snapshot_session(service) as session:
                rows = _rows(session, conditions)
                corpus = _prepare_corpus(session, (service.engine, actor, prefix, None, profile_hash), rows)
                meta_rows = session.execute(_joined_query(
                    KnowledgeChunk.chunk_id, SourceFile.relative_path, SourceFile.kind,
                    SourceFile.last_sync_at,
                ).where(*conditions)).mappings()
                metadata = {r["chunk_id"]: dict(r) for r in meta_rows}
                if vector_profile is not None:
                    result = session.execute(_joined_query(
                        KnowledgeChunk.chunk_id, ChunkEmbedding.embedding,
                    ).join(ChunkEmbedding, ChunkEmbedding.chunk_id == KnowledgeChunk.chunk_id).where(
                        *conditions, ChunkEmbedding.embedding_profile_hash == vector_profile,
                        SourceFile.vector_view_id == KnowledgeChunk.view_id,
                        SourceFile.vector_profile_hash == vector_profile,
                    ))
                    vectors = {cid: [float(v) for v in vector] for cid, vector in result}
                # Copy ORM-independent data before the transaction closes.
                rows = tuple(dict(row) for row in rows)
                frequencies = deepcopy(corpus.term_frequencies)
        except SQLAlchemyError:
            raise KnowledgeError("SEARCH_SCOPE_UNAVAILABLE", "资料检索范围暂不可读取。", 503) from None
        return cls(service, actor, prefix, rows, frequencies, vectors, metadata, profile_hash, vector_profile)

    @property
    def source_metadata(self):
        return {(r["file_id"], r["revision_id"], r["view_id"]):
                self.metadata[r["chunk_id"]] | {"title": r["title"]} for r in self.rows}

    def _candidate(self, candidate):
        result = dict(candidate) | deepcopy(self.metadata[candidate["chunk_id"]])
        result["title"] = self._by_id[candidate["chunk_id"]]["title"]
        result["index_profile_hash"] = self.index_profile_hash
        return result

    def lexical(self, query, translation=None, limit=20):
        _limit(limit)
        expression = bilingual_expression(query, translation)
        if not self.rows or not expression:
            return []
        documents = [{"chunk_id": r["chunk_id"], "lexical": r["stored_vector"]} for r in self.rows]
        try:
            # PG still owns dictionary normalization and identifier phrase matching;
            # these statements contain only the frozen records, never live grants.
            with Session(self.service.engine) as session:
                compiled = session.scalar(text("SELECT CAST(to_tsquery('simple'::regconfig, :expression) AS text)"),
                                          {"expression": expression})
                matching = set(session.scalars(_MATCHES, {"documents": documents, "expression": expression}))
        except SQLAlchemyError:
            raise KnowledgeError("LEXICAL_INDEX_UNAVAILABLE", "词法索引暂不可用。", 503) from None
        terms = tuple(dict.fromkeys(re.findall(r"'([^']+)'", compiled)))
        scores, _ = score_bm25(self.frequencies, terms)
        if not matching <= scores.keys():
            raise KnowledgeError("INDEX_EVIDENCE_MISMATCH", "检索证据与固定原文不一致。", 409)
        ranked = _ranked_candidates(self.rows, {c: scores[c] for c in matching}, limit)
        return [self._candidate(candidate) for candidate in ranked]

    def vector(self, query_vector, limit=20):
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
        documents = [{"chunk_id": cid, "embedding": json.dumps(vector, separators=(",", ":"))}
                     for cid, vector in self.vectors.items()]
        try:
            with Session(self.service.engine) as session:
                ranked = session.execute(_COSINE, {"documents": documents, "query": json.dumps(values),
                                                   "limit": limit}).all()
        except SQLAlchemyError:
            raise KnowledgeError("VECTOR_INDEX_UNAVAILABLE", "向量索引暂不可用。", 503) from None
        fields = ("chunk_id", "file_id", "revision_id", "view_id", "text", "locator", "section_path")
        return [self._candidate({k: self._by_id[cid][k] for k in fields} | {"score": 1.0-float(distance)})
                for cid, distance in ranked]

    def read_revision(self, file_id, revision_id=None, line_start=None, line_end=None,
                      view_id=None, page=None, *, actor=None):
        identity = (file_id, revision_id, view_id)
        if identity not in self._identities:
            raise KnowledgeError("FILE_NOT_FOUND", "找不到本次获授权的资料或版本。", 404)
        args = {"file_id": file_id, "revision_id": revision_id, "view_id": view_id}
        args.update({k: v for k, v in (("line_start", line_start), ("line_end", line_end), ("page", page))
                     if v is not None})
        key = tuple(sorted(args.items()))
        if key not in self._read_cache:
            # A captured triple is the only authority here. The underlying reader
            # still checks source identity and snapshot bytes, but not live grants.
            try:
                self._read_cache[key] = self.service.read_revision(**args, actor=OWNER)
            except KnowledgeError as error:
                if error.code == "SERVICE_NOT_READY":
                    raise KnowledgeError("SERVICE_NOT_READY", "资料服务暂不可用。", 503) from None
                raise KnowledgeError("EVIDENCE_UNAVAILABLE", "检索证据暂不可读取。", 503) from None
        return deepcopy(self._read_cache[key])
