import os
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text

from noodlekb.test_database import checked_test_database


@pytest.fixture
def database(monkeypatch):
    url = os.environ.get("NOODLE_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set NOODLE_TEST_DATABASE_URL to run real PostgreSQL integration tests.")
    database_config = checked_test_database(url)
    schema = "g1test_" + uuid4().hex
    admin = create_engine(database_config.url, connect_args=database_config.connect_args("public"))
    schema_created = False
    engine = None
    try:
        with admin.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        schema_created = True
        engine = create_engine(database_config.url, connect_args=database_config.connect_args(schema))
        config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
        with engine.connect() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "head")

        def isolated_http_engine(raw_url, **kwargs):
            requested = checked_test_database(raw_url)
            if requested.url != database_config.url:
                raise ValueError("HTTP integration tests must use the same test database as the fixture")
            # The app creates its own pool. Keep that pool in this test's schema,
            # without the old process-wide PGOPTIONS side effect.
            kwargs["connect_args"] = database_config.connect_args(schema)
            return create_engine(database_config.url, **kwargs)

        monkeypatch.setattr("noodlekb.api.create_engine", isolated_http_engine)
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
