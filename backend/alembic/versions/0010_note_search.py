"""Index local, current managed note revisions separately from source evidence."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR

revision = "0010_note_search"
down_revision = "0009_workbench_chat"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "note_search_chunks",
        sa.Column("note_revision_id", sa.String(36),
                  sa.ForeignKey("note_revisions.revision_id", ondelete="CASCADE"), primary_key=True),
        sa.Column("ordinal", sa.Integer(), primary_key=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("locator", JSONB(), nullable=False),
        sa.Column("lexical", TSVECTOR(), nullable=False),
    )
    op.create_index("ix_note_search_chunks_lexical", "note_search_chunks", ["lexical"],
                    postgresql_using="gin")


def downgrade():
    op.drop_index("ix_note_search_chunks_lexical", table_name="note_search_chunks")
    op.drop_table("note_search_chunks")
