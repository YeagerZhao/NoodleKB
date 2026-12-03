"""Add PDF parser results and durable single-consumer jobs."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0002_pdf_parse_jobs"
down_revision = "0001_markdown_core"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("files", sa.Column("kind", sa.String(16), server_default="MARKDOWN", nullable=False))
    op.add_column("parsed_views", sa.Column("internal_output_ref", sa.Text(), nullable=True))
    op.add_column("parsed_views", sa.Column("output_sha256", sa.String(64), nullable=True))
    op.create_table(
        "pdf_parse_jobs",
        sa.Column("job_id", sa.String(36), primary_key=True),
        sa.Column("revision_id", sa.String(36), sa.ForeignKey("file_revisions.revision_id"), nullable=False),
        sa.Column("parse_profile_hash", sa.String(64), nullable=False),
        sa.Column("profile", JSONB, nullable=False),
        sa.Column("page_count", sa.Integer(), nullable=False),
        sa.Column("allow_cloud", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("remote_batch_id", sa.Text(), nullable=True),
        sa.Column("view_id", sa.String(36), sa.ForeignKey("parsed_views.view_id"), nullable=True),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("poll_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("revision_id", "parse_profile_hash", name="uq_pdf_parse_job_input"),
        sa.CheckConstraint("page_count > 0 AND poll_count >= 0", name="ck_pdf_parse_job_counts"),
        sa.CheckConstraint(
            "status IN ('QUEUED', 'RESERVING', 'UPLOADING', 'POLLING', 'READY', 'FAILED', 'NEEDS_REVIEW')",
            name="ck_pdf_parse_job_status",
        ),
    )


def downgrade() -> None:
    # The previous reader cannot use PDF snapshots or cloud job history.
    if op.get_bind().execute(sa.text("SELECT EXISTS (SELECT 1 FROM pdf_parse_jobs)")).scalar_one():
        raise RuntimeError("PDF jobs exist. Preserve their history and use a forward migration.")
    op.drop_table("pdf_parse_jobs")
    op.drop_column("parsed_views", "output_sha256")
    op.drop_column("parsed_views", "internal_output_ref")
    op.drop_column("files", "kind")
