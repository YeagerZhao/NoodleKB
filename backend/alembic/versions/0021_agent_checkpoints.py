"""Install the pinned LangGraph PostgresSaver in the library's own schema."""
from alembic import op
from sqlalchemy import Column, text
from sqlalchemy.dialects.postgresql import JSONB

revision = "0021_agent_checkpoints"
down_revision = "0020_project_roots"
depends_on = None
branch_labels = None


def upgrade():
    from langgraph.checkpoint.postgres import PostgresSaver

    op.add_column("workbench_chat_turns", Column("agent", JSONB))
    # These are new tables. Build their indexes transactionally alongside the
    # schema, with no DDL from a running agent and no separate pool/search_path.
    for version, statement in enumerate(PostgresSaver.MIGRATIONS[:10]):
        op.execute(statement.replace(" CONCURRENTLY", "").replace(" IF NOT EXISTS", ""))
        op.execute(f"INSERT INTO checkpoint_migrations (v) VALUES ({version})")


def downgrade():
    if op.get_bind().scalar(text("SELECT EXISTS (SELECT 1 FROM checkpoints)")):
        raise RuntimeError("Finish pending agent tasks or restore the pre-upgrade backup.")
    op.drop_column("workbench_chat_turns", "agent")
    for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints", "checkpoint_migrations"):
        op.drop_table(table)
