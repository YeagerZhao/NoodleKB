"""Bind the library to its folders and preserve withdrawn file history."""

from alembic import op
import sqlalchemy as sa

revision = "0003_file_lifecycle"
down_revision = "0002_pdf_parse_jobs"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "library_binding",
        sa.Column("slot", sa.Integer(), primary_key=True),
        sa.Column("knowledge_root", sa.Text(), nullable=False),
        sa.Column("data_root", sa.Text(), nullable=False),
        sa.CheckConstraint("slot = 1", name="ck_library_binding_singleton"),
    )
    op.add_column("files", sa.Column("fs_identity", sa.Text()))
    op.add_column("files", sa.Column("withdrawn_at", sa.DateTime(timezone=True)))
    op.add_column("files", sa.Column("observation_error", sa.String(64)))
    op.create_index(
        "uq_files_active_path_key", "files", ["path_key"], unique=True,
        postgresql_where=sa.text("withdrawn_at IS NULL"),
    )
    op.drop_constraint("uq_files_path_key", "files", type_="unique")


def downgrade():
    # The old reader would treat withdrawn records as visible again.
    if op.get_bind().execute(sa.text("SELECT EXISTS (SELECT 1 FROM files WHERE withdrawn_at IS NOT NULL)")).scalar_one():
        raise RuntimeError("Withdrawn history exists. Preserve it and use a forward migration.")
    op.create_unique_constraint("uq_files_path_key", "files", ["path_key"])
    op.drop_index("uq_files_active_path_key", table_name="files")
    op.drop_column("files", "observation_error")
    op.drop_column("files", "withdrawn_at")
    op.drop_column("files", "fs_identity")
    op.drop_table("library_binding")
