"""Keep logical project prefixes stable while binding a local directory."""
from alembic import op
import sqlalchemy as sa


revision = "0020_project_roots"
down_revision = "0019_mcp_control"
depends_on = None
branch_labels = None


def upgrade():
    op.add_column("projects", sa.Column("root_path", sa.Text()))
    op.add_column("projects", sa.Column("root_identity", sa.Text()))
    # Existing projects retain the previous ability to organize files.
    op.add_column("projects", sa.Column("allow_moves", sa.Boolean(), nullable=False, server_default=sa.true()))
    op.alter_column("projects", "allow_moves", server_default=sa.false())


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM projects WHERE root_path IS NOT NULL OR NOT allow_moves)")):
        raise RuntimeError("Restore the pre-upgrade backup to avoid losing directory bindings or move restrictions.")
    op.drop_column("projects", "allow_moves")
    op.drop_column("projects", "root_identity")
    op.drop_column("projects", "root_path")
