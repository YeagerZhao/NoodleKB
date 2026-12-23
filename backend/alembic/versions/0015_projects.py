"""Owner project boundaries, resumable preparations and request receipts."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0015_projects"
down_revision = "0014_navigation"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "projects",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("workspace", sa.Text, nullable=False),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("prefix", sa.Text, unique=True, nullable=False),
        sa.UniqueConstraint("workspace", "name"),
    )
    op.create_table(
        "project_runs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("state", sa.Text, nullable=False),
        sa.Column("report", JSONB, nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_project_runs_history", "project_runs", ["project_id", "started_at"])
    op.create_table(
        "project_requests",
        sa.Column("request_id", sa.String(128), primary_key=True),
        sa.Column("run_id", sa.String(36), sa.ForeignKey("project_runs.id"), nullable=False),
        sa.Column("body", JSONB, nullable=False),
    )


def downgrade():
    op.drop_table("project_requests")
    op.drop_table("project_runs")
    op.drop_table("projects")
