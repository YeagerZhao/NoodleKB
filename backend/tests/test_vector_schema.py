"""Pure metadata, PostgreSQL compilation and pgvector codec checks; no DB."""

from importlib.util import module_from_spec, spec_from_file_location
from io import StringIO
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from noodlekb.models import ChunkEmbedding, SourceFile
from noodlekb.vector_types import PublicVector


def migration_sql(direction):
    path = Path(__file__).resolve().parents[1] / "alembic/versions/0006_chunk_embeddings.py"
    spec = spec_from_file_location("chunk_embedding_migration", path)
    migration = module_from_spec(spec)
    spec.loader.exec_module(migration)
    output = StringIO()
    context = MigrationContext.configure(dialect_name="postgresql", opts={"as_sql": True, "output_buffer": output})
    with Operations.context(context):
        getattr(migration, direction)()
    return output.getvalue(), migration


def test_only_vector_type_is_public_qualified_while_source_tables_keep_the_bound_schema():
    table = ChunkEmbedding.__table__
    ddl = str(CreateTable(table).compile(dialect=postgresql.dialect()))
    assert "embedding public.VECTOR(1024) NOT NULL" in ddl
    assert "REFERENCES knowledge_chunks (chunk_id) ON DELETE CASCADE" in ddl
    assert "TIMESTAMP WITH TIME ZONE NOT NULL" in ddl
    assert table.schema is None and SourceFile.__table__.schema is None
    assert list(table.primary_key.columns.keys()) == ["chunk_id"]
    assert all(not column.nullable for column in table.columns)
    assert table.c.embedding_profile_hash.type.length == table.c.input_sha256.type.length == 64


def test_public_vector_preserves_pgvector_bind_and_result_processors():
    dialect = postgresql.dialect()
    standard, qualified = Vector(3), PublicVector(3)
    assert qualified.get_col_spec() == "public.VECTOR(3)"
    encoded = qualified.bind_processor(dialect)([0.25, 0.5, 1.0])
    assert encoded == standard.bind_processor(dialect)([0.25, 0.5, 1.0])
    assert list(qualified.result_processor(dialect, None)(encoded)) == [0.25, 0.5, 1.0]
    assert qualified.bind_processor(dialect)(None) is None
    assert qualified.result_processor(dialect, None)(None) is None


def test_file_vector_pointer_is_nullable_independent_and_has_named_deferred_foreign_key():
    table = SourceFile.__table__
    assert table.c.vector_view_id.nullable and table.c.vector_profile_hash.nullable
    assert table.c.vector_profile_hash.type.length == 64
    foreign_key, = table.c.vector_view_id.foreign_keys
    assert foreign_key.target_fullname == "parsed_views.view_id"
    assert foreign_key.name == "fk_files_vector_view" and foreign_key.use_alter


def test_upgrade_creates_shared_type_and_generated_projection_without_changing_search_path():
    sql, migration = migration_sql("upgrade")
    assert migration.revision == "0006_chunk_embeddings" and migration.down_revision == "0005_lexical_search"
    assert "CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public" in sql
    assert "CREATE TABLE chunk_embeddings" in sql and "embedding public.VECTOR(1024) NOT NULL" in sql
    assert "fk_files_vector_view FOREIGN KEY(vector_view_id) REFERENCES parsed_views (view_id)" in sql
    assert "ON DELETE CASCADE" in sql
    assert "search_path" not in sql.lower()
    assert "public.files" not in sql and "public.knowledge_chunks" not in sql


def test_downgrade_only_discards_derived_vectors_and_leaves_shared_extension_and_history():
    sql, _ = migration_sql("downgrade")
    assert "DROP TABLE chunk_embeddings" in sql
    assert "DROP COLUMN vector_profile_hash" in sql and "DROP COLUMN vector_view_id" in sql
    assert "DROP CONSTRAINT fk_files_vector_view" in sql
    assert "EXTENSION" not in sql and "parsed_views" not in sql and "file_revisions" not in sql
