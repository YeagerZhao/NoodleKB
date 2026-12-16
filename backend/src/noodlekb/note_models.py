"""Notes have their own identity and history; they never become source files."""

from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from .models import Base


ACTIVE_OPERATION_STATES = ("PREPARED", "FILE_APPLIED", "CONFLICT")


class Note(Base):
    __tablename__ = "notes"

    note_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    relative_path: Mapped[str] = mapped_column(Text)
    path_key: Mapped[str] = mapped_column(Text, unique=True)
    source_file_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("files.file_id"), index=True)
    current_revision_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("note_revisions.revision_id", name="fk_notes_current_revision", use_alter=True),
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class NoteRevision(Base):
    __tablename__ = "note_revisions"
    __table_args__ = (
        UniqueConstraint("note_id", "version", name="uq_note_revisions_version"),
        CheckConstraint("version > 0 AND byte_size >= 0", name="ck_note_revision_counts"),
        CheckConstraint("(source_revision_id IS NOT NULL AND source_view_id IS NOT NULL AND source_scope IS NOT NULL) OR "
                        "(source_revision_id IS NULL AND source_view_id IS NULL AND source_scope IS NULL AND "
                        "body_origin IS NOT NULL AND body_origin IN ('USER_AUTHORED','USER_EDITED'))",
                        name="ck_note_revision_binding"),
        CheckConstraint("body_origin IS NULL OR body_origin IN ('USER_AUTHORED','USER_EDITED','INTERNAL_GENERATED')",
                        name="ck_note_revision_body_origin"),
        CheckConstraint("(body_origin IS NOT DISTINCT FROM 'INTERNAL_GENERATED' AND assembly_manifest IS NOT NULL) OR "
                        "(body_origin IS DISTINCT FROM 'INTERNAL_GENERATED' AND assembly_manifest IS NULL)",
                        name="ck_note_revision_generated_manifest"),
    )

    revision_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    note_id: Mapped[str] = mapped_column(String(36), ForeignKey("notes.note_id"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(Text)
    source_revision_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("file_revisions.revision_id"))
    source_view_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("parsed_views.view_id"))
    source_scope: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    snapshot_ref: Mapped[str] = mapped_column(Text)
    content_sha256: Mapped[str] = mapped_column(String(64))
    byte_size: Mapped[int] = mapped_column(BigInteger)
    file_identity: Mapped[str] = mapped_column(Text)
    body_origin: Mapped[str | None] = mapped_column(String(32))
    assembly_manifest: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class NoteSearchChunk(Base):
    __tablename__ = "note_search_chunks"
    __table_args__ = (Index("ix_note_search_chunks_lexical", "lexical", postgresql_using="gin"),)

    note_revision_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("note_revisions.revision_id", ondelete="CASCADE"), primary_key=True)
    ordinal: Mapped[int] = mapped_column(Integer, primary_key=True)
    text: Mapped[str] = mapped_column(Text)
    locator: Mapped[dict] = mapped_column(JSONB)
    lexical: Mapped[str] = mapped_column(TSVECTOR)


class NoteOperation(Base):
    __tablename__ = "note_operations"
    __table_args__ = (
        CheckConstraint("state IN ('PREPARED','FILE_APPLIED','COMPLETED','CONFLICT','CANCELLED')", name="ck_note_operation_state"),
        Index("uq_note_operations_active_path", "path_key", unique=True,
              postgresql_where=text("state IN ('PREPARED','FILE_APPLIED','CONFLICT')")),
    )

    operation_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True)
    request_digest: Mapped[str] = mapped_column(String(64))
    note_id: Mapped[str] = mapped_column(String(36), index=True)  # Reserved before a Note exists.
    path_key: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict] = mapped_column(JSONB)
    base_revision_id: Mapped[str | None] = mapped_column(String(36))
    target_identity: Mapped[str | None] = mapped_column(Text)
    state: Mapped[str] = mapped_column(String(16))
    result: Mapped[dict | None] = mapped_column(JSONB)
    error_code: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
