from datetime import datetime

from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from .vector_types import PublicVector


class Base(DeclarativeBase):
    pass


class ReadClient(Base):
    __tablename__ = "read_clients"

    client_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    token_sha256: Mapped[str] = mapped_column(String(64), unique=True)
    mcp_token_sha256: Mapped[str | None] = mapped_column(String(64), unique=True)
    mcp_policy: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    enabled: Mapped[bool] = mapped_column(Boolean)
    revocation_version: Mapped[int] = mapped_column(Integer, server_default="0")


class ClientGrant(Base):
    __tablename__ = "client_grants"

    client_id: Mapped[str] = mapped_column(String(64), ForeignKey("read_clients.client_id"), primary_key=True)
    file_id: Mapped[str] = mapped_column(String(36), ForeignKey("files.file_id"), primary_key=True)
    revision_id: Mapped[str] = mapped_column(String(36), ForeignKey("file_revisions.revision_id"), primary_key=True)
    view_id: Mapped[str] = mapped_column(String(36), ForeignKey("parsed_views.view_id"), primary_key=True)


class OrganizationOperation(Base):
    __tablename__ = "organization_operations"
    __table_args__ = (
        CheckConstraint("state IN ('PREPARED','COMPLETED','CONFLICT','NEEDS_REVIEW')",
                        name="ck_organization_operation_state"),
        Index("ix_organization_pending", "state", postgresql_where=text("state IN ('PREPARED','NEEDS_REVIEW')")),
    )

    operation_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True)
    request_digest: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict] = mapped_column(JSONB)
    state: Mapped[str] = mapped_column(String(16))
    error_code: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class LibraryBinding(Base):
    __tablename__ = "library_binding"
    __table_args__ = (CheckConstraint("slot = 1", name="ck_library_binding_singleton"),)

    slot: Mapped[int] = mapped_column(Integer, primary_key=True)
    knowledge_root: Mapped[str] = mapped_column(Text)
    data_root: Mapped[str] = mapped_column(Text)


class SourceFile(Base):
    __tablename__ = "files"
    __table_args__ = (
        Index("uq_files_active_path_key", "path_key", unique=True, postgresql_where=text("withdrawn_at IS NULL")),
        CheckConstraint("visibility IN ('PRIVATE', 'SHARED')", name="ck_files_visibility"),
    )

    file_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    relative_path: Mapped[str] = mapped_column(Text)
    path_key: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(String(16), default="MARKDOWN", server_default="MARKDOWN")
    visibility: Mapped[str] = mapped_column(String(16), default="PRIVATE", server_default="PRIVATE")
    observed_revision_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("file_revisions.revision_id", name="fk_files_observed_revision", use_alter=True),
        nullable=True,
    )
    indexed_view_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("parsed_views.view_id", name="fk_files_indexed_view", use_alter=True), nullable=True,
    )
    indexed_profile_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    vector_view_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("parsed_views.view_id", name="fk_files_vector_view", use_alter=True), nullable=True,
    )
    vector_profile_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(16))
    last_sync_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    fs_identity: Mapped[str | None] = mapped_column(Text)
    withdrawn_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    observation_error: Mapped[str | None] = mapped_column(String(64))


class FileRevision(Base):
    __tablename__ = "file_revisions"
    __table_args__ = (CheckConstraint("byte_size >= 0", name="ck_file_revisions_byte_size"),)

    revision_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    file_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("files.file_id", name="fk_file_revisions_file"), index=True
    )
    content_sha256: Mapped[str] = mapped_column(String(64))
    snapshot_ref: Mapped[str] = mapped_column(Text)
    byte_size: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ParsedView(Base):
    __tablename__ = "parsed_views"
    __table_args__ = (
        UniqueConstraint("revision_id", "parse_profile_hash", name="uq_parsed_views_revision_profile"),
    )

    view_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    revision_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("file_revisions.revision_id", name="fk_parsed_views_revision")
    )
    parse_profile_hash: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(Text)
    headings: Mapped[list] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(16))
    internal_output_ref: Mapped[str | None] = mapped_column(Text)
    output_sha256: Mapped[str | None] = mapped_column(String(64))


class EvidenceAnchor(Base):
    __tablename__ = "evidence_anchors"

    anchor_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    view_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("parsed_views.view_id", name="fk_evidence_anchors_view"), index=True
    )
    revision_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("file_revisions.revision_id", name="fk_evidence_anchors_revision")
    )
    locator: Mapped[dict] = mapped_column(JSONB)


class ParseJob(Base):
    __tablename__ = "pdf_parse_jobs"
    __table_args__ = (
        UniqueConstraint("revision_id", "parse_profile_hash", name="uq_pdf_parse_job_input"),
        CheckConstraint("page_count > 0 AND poll_count >= 0", name="ck_pdf_parse_job_counts"),
        CheckConstraint(
            "status IN ('QUEUED', 'RESERVING', 'UPLOADING', 'POLLING', 'READY', 'FAILED', 'NEEDS_REVIEW')",
            name="ck_pdf_parse_job_status",
        ),
    )

    job_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    revision_id: Mapped[str] = mapped_column(String(36), ForeignKey("file_revisions.revision_id"))
    parse_profile_hash: Mapped[str] = mapped_column(String(64))
    profile: Mapped[dict] = mapped_column(JSONB)
    page_count: Mapped[int] = mapped_column(Integer)
    allow_cloud: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    status: Mapped[str] = mapped_column(String(16))
    remote_batch_id: Mapped[str | None] = mapped_column(Text)
    view_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("parsed_views.view_id"))
    error_code: Mapped[str | None] = mapped_column(String(64))
    poll_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class KnowledgeChunk(Base):
    """A search projection of one immutable parsed view, never a second source."""

    __tablename__ = "knowledge_chunks"
    __table_args__ = (
        Index("ix_knowledge_chunks_lexical", "lexical", postgresql_using="gin"),
        Index("ix_knowledge_chunks_view_profile", "view_id", "index_profile_hash"),
    )

    chunk_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    view_id: Mapped[str] = mapped_column(String(36), ForeignKey("parsed_views.view_id"))
    revision_id: Mapped[str] = mapped_column(String(36), ForeignKey("file_revisions.revision_id"))
    ordinal: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    locator: Mapped[dict] = mapped_column(JSONB)
    section_path: Mapped[list] = mapped_column(JSONB)
    index_profile_hash: Mapped[str] = mapped_column(String(64))
    lexical: Mapped[str] = mapped_column(TSVECTOR)


class ChunkEmbedding(Base):
    """One replaceable vector projection per existing, version-fixed chunk."""

    __tablename__ = "chunk_embeddings"

    chunk_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("knowledge_chunks.chunk_id", name="fk_chunk_embeddings_chunk", ondelete="CASCADE"),
        primary_key=True,
    )
    embedding_profile_hash: Mapped[str] = mapped_column(String(64))
    input_sha256: Mapped[str] = mapped_column(String(64))
    embedding: Mapped[list[float]] = mapped_column(PublicVector(1024))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


# Register separate note tables after Base and all source models are defined.
from . import note_models as _note_models  # noqa: E402,F401

from . import generation_models as _generation_models  # noqa: E402,F401
