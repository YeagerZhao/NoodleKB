"""Persist scoped workbench chat threads and fenced turn state."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0009_workbench_chat"
down_revision = "0008_note_generation"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("workbench_chat_threads",
                    sa.Column("thread_id", sa.String(36), primary_key=True),
                    sa.Column("owner_id", sa.String(72), nullable=False))
    op.create_table(
        "workbench_chat_turns",
        sa.Column("turn_id", sa.String(36), primary_key=True),
        sa.Column("thread_id", sa.String(36), sa.ForeignKey("workbench_chat_threads.thread_id"), nullable=False),
        sa.Column("owner_id", sa.String(72), nullable=False),
        sa.Column("client_turn_id", sa.String(64), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("scope", JSONB, nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("stage", sa.String(24), nullable=False),
        sa.Column("execution_id", sa.String(36), nullable=False),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("events", JSONB, nullable=False),
        sa.Column("result", JSONB),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("owner_id", "client_turn_id", name="uq_workbench_chat_owner_turn"),
    )
    op.create_index("ix_workbench_chat_turns_thread_id", "workbench_chat_turns", ["thread_id"])


def downgrade():
    op.drop_table("workbench_chat_turns")
    op.drop_table("workbench_chat_threads")
