"""Independent source-bound notes, immutable revisions and durable write operations."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0007_note_storage"
down_revision = "0006_chunk_embeddings"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "notes",
        sa.Column("note_id", sa.String(36), primary_key=True),
        sa.Column("relative_path", sa.Text(), nullable=False),
        sa.Column("path_key", sa.Text(), nullable=False),
        sa.Column("source_file_id", sa.String(36), sa.ForeignKey("files.file_id"), nullable=False),
        sa.Column("current_revision_id", sa.String(36)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("path_key", name="uq_notes_path_key"),
    )
    op.create_index("ix_notes_source_file_id", "notes", ["source_file_id"])
    op.create_table(
        "note_revisions",
        sa.Column("revision_id", sa.String(36), primary_key=True),
        sa.Column("note_id", sa.String(36), sa.ForeignKey("notes.note_id"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("source_revision_id", sa.String(36), sa.ForeignKey("file_revisions.revision_id"), nullable=False),
        sa.Column("source_view_id", sa.String(36), sa.ForeignKey("parsed_views.view_id"), nullable=False),
        sa.Column("source_scope", postgresql.JSONB(), nullable=False),
        sa.Column("snapshot_ref", sa.Text(), nullable=False),
        sa.Column("content_sha256", sa.String(64), nullable=False),
        sa.Column("byte_size", sa.BigInteger(), nullable=False),
        sa.Column("file_identity", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("note_id", "version", name="uq_note_revisions_version"),
        sa.CheckConstraint("version > 0 AND byte_size >= 0", name="ck_note_revision_counts"),
    )
    op.create_index("ix_note_revisions_note_id", "note_revisions", ["note_id"])
    op.create_foreign_key("fk_notes_current_revision", "notes", "note_revisions", ["current_revision_id"], ["revision_id"])
    op.create_table(
        "note_operations",
        sa.Column("operation_id", sa.String(36), primary_key=True),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("request_digest", sa.String(64), nullable=False),
        sa.Column("note_id", sa.String(36), nullable=False),
        sa.Column("path_key", sa.Text(), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("base_revision_id", sa.String(36)),
        sa.Column("target_identity", sa.Text()),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("result", postgresql.JSONB()),
        sa.Column("error_code", sa.String(64)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("idempotency_key", name="uq_note_operations_idempotency_key"),
        sa.CheckConstraint("state IN ('PREPARED','FILE_APPLIED','COMPLETED','CONFLICT','CANCELLED')", name="ck_note_operation_state"),
    )
    op.create_index("ix_note_operations_note_id", "note_operations", ["note_id"])
    op.create_index("uq_note_operations_active_path", "note_operations", ["path_key"], unique=True,
                    postgresql_where=sa.text("state IN ('PREPARED','FILE_APPLIED','CONFLICT')"))


def downgrade():
    for table in ("notes", "note_revisions", "note_operations"):
        if op.get_bind().execute(sa.text(f"SELECT EXISTS (SELECT 1 FROM {table})")).scalar_one():
            raise RuntimeError("Note history or operations exist. Preserve them and use a forward migration.")
    op.drop_table("note_operations")
    op.drop_constraint("fk_notes_current_revision", "notes", type_="foreignkey")
    op.drop_table("note_revisions")
    op.drop_table("notes")
