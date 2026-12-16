"""Disposable navigation index. Never consult these rows for authorization."""
from sqlalchemy import CheckConstraint, Column, ForeignKey, Table, Text
from sqlalchemy.dialects.postgresql import JSONB

from .models import Base


nodes = Table(
    "graph_nodes", Base.metadata,
    Column("node_id", Text, primary_key=True),
    Column("kind", Text, nullable=False),
    Column("data", JSONB, nullable=False),
    CheckConstraint("kind IN ('source','note','topic')", name="ck_graph_nodes_kind"),
)
edges = Table(
    "graph_edges", Base.metadata,
    Column("origin", Text, ForeignKey("graph_nodes.node_id", ondelete="CASCADE"), primary_key=True),
    Column("target", Text, ForeignKey("graph_nodes.node_id", ondelete="CASCADE"), primary_key=True),
    Column("relation", Text, nullable=False),
    Column("data", JSONB, nullable=False),
    CheckConstraint("relation IN ('source','topic','link')", name="ck_graph_edges_relation"),
)
