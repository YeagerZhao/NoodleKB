"""Recoverable note generation and trusted generated revision attribution."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0008_note_generation"
down_revision = "0007_note_storage"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "note_generation_jobs",
        sa.Column("job_id", sa.String(36), primary_key=True),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("request_digest", sa.String(64), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("input", postgresql.JSONB(), nullable=False),
        sa.Column("progress", postgresql.JSONB(), nullable=False),
        sa.Column("result", postgresql.JSONB()),
        sa.Column("error_code", sa.String(64)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("idempotency_key", name="uq_note_generation_jobs_idempotency_key"),
        sa.CheckConstraint("state IN ('QUEUED','RUNNING','FAILED','COMPLETED')", name="ck_note_generation_job_state"),
    )
    op.create_table(
        "note_atom_results",
        sa.Column("result_id", sa.String(36), primary_key=True),
        sa.Column("job_id", sa.String(36), sa.ForeignKey("note_generation_jobs.job_id"), nullable=False),
        sa.Column("atom_key", sa.String(128), nullable=False),
        sa.Column("input_sha256", sa.String(64), nullable=False),
        sa.Column("body", postgresql.JSONB(), nullable=False),
        sa.Column("content_sha256", sa.String(64), nullable=False),
        sa.Column("usage", postgresql.JSONB()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("job_id", "atom_key", "input_sha256", name="uq_note_atom_result_input"),
    )
    op.create_index("ix_note_atom_results_job_id", "note_atom_results", ["job_id"])
    # Successful results are an append-only ledger, including direct SQL callers.
    op.execute("""CREATE FUNCTION reject_note_atom_result_change() RETURNS trigger
                  LANGUAGE plpgsql AS $$ BEGIN
                  RAISE EXCEPTION 'Validated Atom results are immutable'; END; $$""")
    op.execute("""CREATE TRIGGER note_atom_result_immutable BEFORE UPDATE OR DELETE
                  ON note_atom_results FOR EACH ROW EXECUTE FUNCTION reject_note_atom_result_change()""")
    op.add_column("note_revisions", sa.Column("body_origin", sa.String(32)))
    op.add_column("note_revisions", sa.Column("assembly_manifest", postgresql.JSONB(none_as_null=True)))
    op.create_check_constraint("ck_note_revision_body_origin", "note_revisions",
                               "body_origin IS NULL OR body_origin IN ('USER_AUTHORED','USER_EDITED','INTERNAL_GENERATED')")
    op.create_check_constraint("ck_note_revision_generated_manifest", "note_revisions",
                               "(body_origin IS NOT DISTINCT FROM 'INTERNAL_GENERATED' AND assembly_manifest IS NOT NULL) OR "
                               "(body_origin IS DISTINCT FROM 'INTERNAL_GENERATED' AND assembly_manifest IS NULL)")


def downgrade():
    for table in ("note_generation_jobs", "note_atom_results"):
        if op.get_bind().execute(sa.text(f"SELECT EXISTS (SELECT 1 FROM {table})")).scalar_one():
            raise RuntimeError("Generation history exists. Preserve it and use a forward migration.")
    if op.get_bind().execute(sa.text(
            "SELECT EXISTS (SELECT 1 FROM note_revisions WHERE body_origin IS NOT NULL OR assembly_manifest IS NOT NULL)"
    )).scalar_one():
        raise RuntimeError("Revision attribution exists. Preserve it and use a forward migration.")
    op.drop_constraint("ck_note_revision_generated_manifest", "note_revisions", type_="check")
    op.drop_constraint("ck_note_revision_body_origin", "note_revisions", type_="check")
    op.drop_column("note_revisions", "assembly_manifest")
    op.drop_column("note_revisions", "body_origin")
    op.drop_table("note_atom_results")
    op.execute("DROP FUNCTION reject_note_atom_result_change()")
    op.drop_table("note_generation_jobs")
