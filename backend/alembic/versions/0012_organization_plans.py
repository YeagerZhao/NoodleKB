"""Retain the owner's organization decisions across reloads and process restarts."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0012_organization_plans"
down_revision = "0011_organization_operations"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "organization_plans",
        sa.Column("plan_id", sa.String(36), primary_key=True),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("data", JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("state IN ('PLANNING','READY','REJECTED','FAILED')",
                           name="ck_organization_plan_state"),
    )


def downgrade():
    op.drop_table("organization_plans")
