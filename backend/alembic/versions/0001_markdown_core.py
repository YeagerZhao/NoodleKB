"""Create the first four document identity and revision tables."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0001_markdown_core"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "files",
        sa.Column("file_id", sa.String(36), primary_key=True),
        sa.Column("relative_path", sa.Text(), nullable=False),
        sa.Column("path_key", sa.Text(), nullable=False),
        sa.Column("visibility", sa.String(16), nullable=False, server_default="PRIVATE"),
        sa.Column("observed_revision_id", sa.String(36), nullable=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("last_sync_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("path_key", name="uq_files_path_key"),
        sa.CheckConstraint("visibility IN ('PRIVATE', 'SHARED')", name="ck_files_visibility"),
    )
    op.create_table(
        "file_revisions",
        sa.Column("revision_id", sa.String(36), primary_key=True),
        sa.Column("file_id", sa.String(36), nullable=False),
        sa.Column("content_sha256", sa.String(64), nullable=False),
        sa.Column("snapshot_ref", sa.Text(), nullable=False),
        sa.Column("byte_size", sa.BigInteger(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["file_id"], ["files.file_id"], name="fk_file_revisions_file"),
        sa.CheckConstraint("byte_size >= 0", name="ck_file_revisions_byte_size"),
    )
    op.create_table(
        "parsed_views",
        sa.Column("view_id", sa.String(36), primary_key=True),
        sa.Column("revision_id", sa.String(36), nullable=False),
        sa.Column("parse_profile_hash", sa.String(64), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("headings", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.ForeignKeyConstraint(
            ["revision_id"], ["file_revisions.revision_id"], name="fk_parsed_views_revision"
        ),
        sa.UniqueConstraint(
            "revision_id", "parse_profile_hash", name="uq_parsed_views_revision_profile"
        ),
    )
    op.create_table(
        "evidence_anchors",
        sa.Column("anchor_id", sa.String(36), primary_key=True),
        sa.Column("view_id", sa.String(36), nullable=False),
        sa.Column("revision_id", sa.String(36), nullable=False),
        sa.Column("locator", postgresql.JSONB(), nullable=False),
        sa.ForeignKeyConstraint(
            ["view_id"], ["parsed_views.view_id"], name="fk_evidence_anchors_view"
        ),
        sa.ForeignKeyConstraint(
            ["revision_id"], ["file_revisions.revision_id"], name="fk_evidence_anchors_revision"
        ),
    )
    op.create_index("ix_file_revisions_file_id", "file_revisions", ["file_id"])
    op.create_index("ix_evidence_anchors_view_id", "evidence_anchors", ["view_id"])
    # 最后再加当前版本指针，避免建表顺序形成循环。
    op.create_foreign_key(
        "fk_files_observed_revision", "files", "file_revisions",
        ["observed_revision_id"], ["revision_id"],
    )


def downgrade() -> None:
    op.drop_constraint("fk_files_observed_revision", "files", type_="foreignkey")
    op.drop_table("evidence_anchors")
    op.drop_table("parsed_views")
    op.drop_table("file_revisions")
    op.drop_table("files")
