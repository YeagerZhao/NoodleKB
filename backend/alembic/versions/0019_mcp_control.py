"""Separate MCP credentials, explicit delegations and owner decisions."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0019_mcp_control"
down_revision = "0018_note_concepts"
branch_labels = depends_on = None


def upgrade():
    # Never promote an existing HTTP secret to an MCP credential.
    op.add_column("read_clients", sa.Column("mcp_token_sha256", sa.String(64), unique=True))
    op.add_column("read_clients", sa.Column("mcp_policy", JSONB))
    op.create_table("mcp_approvals",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("client_id", sa.String(64), sa.ForeignKey("read_clients.client_id"), nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("request_key", sa.String(128), nullable=False),
        sa.Column("summary", sa.Text, nullable=False),
        sa.Column("details", sa.Text, nullable=False),
        sa.Column("payload", JSONB, nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("result", JSONB),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("client_id", "version", "kind", "request_key"))
    op.create_table("mcp_events",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("client_id", sa.String(64), nullable=False),
        sa.Column("tool", sa.String(64), nullable=False),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("result", sa.String(64), nullable=False),
        sa.Column("duration_ms", sa.Integer, nullable=False))


def downgrade():
    op.drop_table("mcp_events")
    op.drop_table("mcp_approvals")
    op.drop_column("read_clients", "mcp_policy")
    op.drop_column("read_clients", "mcp_token_sha256")
