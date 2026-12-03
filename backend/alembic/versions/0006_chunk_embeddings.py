"""Replaceable chunk vectors and an independently published file pointer."""

from alembic import op
import sqlalchemy as sa

from noodlekb.vector_types import PublicVector


revision = "0006_chunk_embeddings"
down_revision = "0005_lexical_search"
branch_labels = None
depends_on = None


def upgrade():
    # The type is shared; source/search tables remain in the bound app schema.
    op.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
    op.add_column("files", sa.Column("vector_view_id", sa.String(36), nullable=True))
    op.add_column("files", sa.Column("vector_profile_hash", sa.String(64), nullable=True))
    op.create_foreign_key("fk_files_vector_view", "files", "parsed_views", ["vector_view_id"], ["view_id"])
    op.create_table(
        "chunk_embeddings",
        sa.Column("chunk_id", sa.String(36),
                  sa.ForeignKey("knowledge_chunks.chunk_id", name="fk_chunk_embeddings_chunk", ondelete="CASCADE"),
                  primary_key=True),
        sa.Column("embedding_profile_hash", sa.String(64), nullable=False),
        sa.Column("input_sha256", sa.String(64), nullable=False),
        sa.Column("embedding", PublicVector(1024), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade():
    # Discard only generated vectors/pointers, never sources or shared extensions.
    op.drop_table("chunk_embeddings")
    op.drop_constraint("fk_files_vector_view", "files", type_="foreignkey")
    op.drop_column("files", "vector_profile_hash")
    op.drop_column("files", "vector_view_id")
