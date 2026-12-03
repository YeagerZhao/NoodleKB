"""Version-scoped lexical chunks and an atomically published index pointer."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0005_lexical_search"
down_revision = "0004_read_clients"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("files", sa.Column("indexed_view_id", sa.String(36), nullable=True))
    op.add_column("files", sa.Column("indexed_profile_hash", sa.String(64), nullable=True))
    op.create_foreign_key("fk_files_indexed_view", "files", "parsed_views", ["indexed_view_id"], ["view_id"])
    op.create_table(
        "knowledge_chunks",
        sa.Column("chunk_id", sa.String(36), primary_key=True),
        sa.Column("view_id", sa.String(36), sa.ForeignKey("parsed_views.view_id"), nullable=False),
        sa.Column("revision_id", sa.String(36), sa.ForeignKey("file_revisions.revision_id"), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("locator", postgresql.JSONB(), nullable=False),
        sa.Column("section_path", postgresql.JSONB(), nullable=False),
        sa.Column("index_profile_hash", sa.String(64), nullable=False),
        sa.Column("lexical", postgresql.TSVECTOR(), nullable=False),
    )
    op.create_index("ix_knowledge_chunks_lexical", "knowledge_chunks", ["lexical"], postgresql_using="gin")
    op.create_index("ix_knowledge_chunks_view_profile", "knowledge_chunks", ["view_id", "index_profile_hash"])


def downgrade():
    # Only generated search data is discarded; source IDs, history and grants remain intact.
    op.drop_index("ix_knowledge_chunks_view_profile", table_name="knowledge_chunks")
    op.drop_index("ix_knowledge_chunks_lexical", table_name="knowledge_chunks")
    op.drop_table("knowledge_chunks")
    op.drop_constraint("fk_files_indexed_view", "files", type_="foreignkey")
    op.drop_column("files", "indexed_profile_hash")
    op.drop_column("files", "indexed_view_id")
