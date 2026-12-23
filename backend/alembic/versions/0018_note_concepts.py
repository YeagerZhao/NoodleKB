"""Local, revision-scoped concept assignments, independent of note publication."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0018_note_concepts"
down_revision = "0017_mcp_file_plans"
branch_labels = depends_on = None


def upgrade():
    op.create_table(
        "note_concept_sets",
        sa.Column("project_id", sa.String(36), sa.ForeignKey("projects.id"), primary_key=True),
        sa.Column("revision_id", sa.String(36), sa.ForeignKey("note_revisions.revision_id"), primary_key=True),
        sa.Column("items", JSONB, nullable=False),
        sa.Column("method", sa.String(20), nullable=False),
        sa.Column("usage", JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )


def downgrade():
    op.drop_table("note_concept_sets")
