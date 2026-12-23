"""Project thread bindings and file operation receipts."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0016_project_chat"
down_revision = "0015_projects"
branch_labels = depends_on = None


def upgrade():
    op.add_column("workbench_chat_threads", sa.Column("project_id", sa.String(36),
                                                       sa.ForeignKey("projects.id"), nullable=True))
    op.create_index("ix_chat_project", "workbench_chat_threads", ["project_id", "owner_id"])
    op.create_table("project_file_operations",
        sa.Column("request_id", sa.String(128), primary_key=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("state", sa.Text, nullable=False),
        sa.Column("data", JSONB, nullable=False),
    )


def downgrade():
    op.drop_table("project_file_operations")
    op.drop_index("ix_chat_project", table_name="workbench_chat_threads")
    op.drop_column("workbench_chat_threads", "project_id")
