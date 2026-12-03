import os
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text


@pytest.fixture
def database(monkeypatch):
    url = os.environ.get("NOODLE_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set NOODLE_TEST_DATABASE_URL to run real PostgreSQL integration tests.")
    schema = "g1test_" + uuid4().hex
    admin = create_engine(url, connect_args={"options": "-csearch_path=public"})
    schema_created = False
    engine = None
    try:
        with admin.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        schema_created = True
        monkeypatch.setenv("PGOPTIONS", f"-csearch_path={schema}")
        monkeypatch.setenv("NOODLE_DATABASE_URL", url)
        config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
        command.upgrade(config, "head")
        engine = create_engine(url, connect_args={"options": f"-csearch_path={schema}"})
        yield engine
    finally:
        try:
            if engine is not None:
                engine.dispose()
        finally:
            try:
                if schema_created:
                    # Only this test's generated schema is removed, including after migration failure.
                    assert schema.startswith("g1test_") and len(schema) == 39
                    with admin.begin() as connection:
                        connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            finally:
                # A failed DROP must not leave the admin connection pool open.
                admin.dispose()


@pytest.fixture
def roots(tmp_path):
    knowledge = tmp_path / "knowledge"
    data = tmp_path / "data"
    knowledge.mkdir()
    return knowledge, data
