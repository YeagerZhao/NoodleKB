"""Read-only client credentials and exact revision/view grants."""

from alembic import op
import sqlalchemy as sa

revision = "0004_read_clients"
down_revision = "0003_file_lifecycle"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "read_clients",
        sa.Column("client_id", sa.String(64), primary_key=True),
        sa.Column("token_sha256", sa.String(64), nullable=False, unique=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
    )
    op.create_table(
        "client_grants",
        sa.Column("client_id", sa.String(64), sa.ForeignKey("read_clients.client_id"), primary_key=True),
        sa.Column("file_id", sa.String(36), sa.ForeignKey("files.file_id"), primary_key=True),
        sa.Column("revision_id", sa.String(36), sa.ForeignKey("file_revisions.revision_id"), primary_key=True),
        sa.Column("view_id", sa.String(36), sa.ForeignKey("parsed_views.view_id"), primary_key=True),
    )


def downgrade():
    if op.get_bind().execute(sa.text("SELECT EXISTS (SELECT 1 FROM read_clients)")).scalar_one():
        raise RuntimeError("Client access settings exist. Preserve them and use a forward migration.")
    op.drop_table("client_grants")
    op.drop_table("read_clients")
