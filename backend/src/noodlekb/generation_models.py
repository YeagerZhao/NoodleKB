"""Durable generation progress and immutable, validated Atom results."""

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .models import Base


class GenerationJob(Base):
    __tablename__ = "note_generation_jobs"
    __table_args__ = (
        CheckConstraint("state IN ('QUEUED','RUNNING','FAILED','COMPLETED')", name="ck_note_generation_job_state"),
    )

    job_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True)
    request_digest: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(16))
    input: Mapped[dict] = mapped_column(JSONB)
    progress: Mapped[dict] = mapped_column(JSONB)
    result: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    error_code: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AtomResult(Base):
    """Only checked successful outputs belong here; attempts live in job progress."""

    __tablename__ = "note_atom_results"
    __table_args__ = (
        UniqueConstraint("job_id", "atom_key", "input_sha256", name="uq_note_atom_result_input"),
    )

    result_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    job_id: Mapped[str] = mapped_column(String(36), ForeignKey("note_generation_jobs.job_id"), index=True)
    atom_key: Mapped[str] = mapped_column(String(128))
    input_sha256: Mapped[str] = mapped_column(String(64))
    body: Mapped[dict] = mapped_column(JSONB)
    content_sha256: Mapped[str] = mapped_column(String(64))
    usage: Mapped[dict | str | None] = mapped_column(JSONB(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
