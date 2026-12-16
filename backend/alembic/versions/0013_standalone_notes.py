"""Allow private user notes with no material or generated provenance."""
from alembic import op
import sqlalchemy as sa

revision = "0013_standalone_notes"
down_revision = "0012_organization_plans"
branch_labels = None
depends_on = None


def _set_nullable(nullable):
    op.alter_column("notes", "source_file_id", nullable=nullable)
    for column in ("source_revision_id", "source_view_id", "source_scope"):
        op.alter_column("note_revisions", column, nullable=nullable)


def upgrade():
    _set_nullable(True)
    op.create_check_constraint(
        "ck_note_revision_binding", "note_revisions",
        "(source_revision_id IS NOT NULL AND source_view_id IS NOT NULL AND source_scope IS NOT NULL) OR "
        "(source_revision_id IS NULL AND source_view_id IS NULL AND source_scope IS NULL AND "
        "body_origin IS NOT NULL AND body_origin IN ('USER_AUTHORED','USER_EDITED'))",
    )


def downgrade():
    if op.get_bind().scalar(sa.text(
        "SELECT EXISTS (SELECT 1 FROM notes WHERE source_file_id IS NULL) OR "
        "EXISTS (SELECT 1 FROM note_operations WHERE payload->>'kind' = 'STANDALONE' "
        "AND state IN ('PREPARED','FILE_APPLIED','CONFLICT'))"
    )):
        raise RuntimeError("Cannot downgrade with standalone notes or pending standalone operations.")
    op.drop_constraint("ck_note_revision_binding", "note_revisions", type_="check")
    _set_nullable(False)
