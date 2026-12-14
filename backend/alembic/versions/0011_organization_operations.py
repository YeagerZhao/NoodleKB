"""Durable, one-file organization receipts and revocation checks."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0011_organization_operations"
down_revision = "0010_note_search"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("read_clients", sa.Column("revocation_version", sa.Integer(), nullable=False, server_default="0"))
    op.create_table(
        "organization_operations",
        sa.Column("operation_id", sa.String(36), primary_key=True),
        sa.Column("idempotency_key", sa.String(128), nullable=False, unique=True),
        sa.Column("request_digest", sa.String(64), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("error_code", sa.String(64)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("state IN ('PREPARED','COMPLETED','CONFLICT','NEEDS_REVIEW')",
                           name="ck_organization_operation_state"),
    )
    op.create_index("ix_organization_pending", "organization_operations", ["state"],
                    postgresql_where=sa.text("state IN ('PREPARED','NEEDS_REVIEW')"))


def downgrade():
    op.drop_table("organization_operations")
    op.drop_column("read_clients", "revocation_version")
