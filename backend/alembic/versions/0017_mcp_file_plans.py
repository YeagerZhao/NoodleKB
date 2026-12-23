"""Keep delegated file requests separate from the owner's organization plans."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0017_mcp_file_plans"
down_revision = "0016_project_chat"
branch_labels = depends_on = None


def upgrade():
    op.create_table(
        "mcp_file_plans",
        sa.Column("plan_id", sa.String(36), primary_key=True),
        sa.Column("client_id", sa.String(64), nullable=False),
        sa.Column("request_key", sa.String(128), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("payload", JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("client_id", "request_key"),
    )


def downgrade():
    op.drop_table("mcp_file_plans")
