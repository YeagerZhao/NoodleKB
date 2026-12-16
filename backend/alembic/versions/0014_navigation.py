"""Rebuildable navigation projection of shared, published notes."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0014_navigation"
down_revision = "0013_standalone_notes"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "graph_nodes",
        sa.Column("node_id", sa.Text, primary_key=True),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("data", JSONB, nullable=False),
        sa.CheckConstraint("kind IN ('source','note','topic')", name="ck_graph_nodes_kind"),
    )
    op.create_table(
        "graph_edges",
        sa.Column("origin", sa.Text, sa.ForeignKey("graph_nodes.node_id", ondelete="CASCADE"), primary_key=True),
        sa.Column("target", sa.Text, sa.ForeignKey("graph_nodes.node_id", ondelete="CASCADE"), primary_key=True),
        sa.Column("relation", sa.Text, nullable=False),
        sa.Column("data", JSONB, nullable=False),
        sa.CheckConstraint("relation IN ('source','topic','link')", name="ck_graph_edges_relation"),
    )


def downgrade():
    op.drop_table("graph_edges")
    op.drop_table("graph_nodes")
