"""Connection-policy tests use no PostgreSQL server or real credentials."""

from contextlib import contextmanager
from pathlib import Path
import runpy
from types import SimpleNamespace

from alembic import context
import pytest
import sqlalchemy

from noodlekb.test_database import checked_test_database

TEST_URL = "postgresql+psycopg://example:synthetic@127.0.0.1/noodlekb_test"


@pytest.mark.parametrize("url", [
    "not-a-database-url:synthetic-secret",
    "postgresql+psycopg://example:synthetic-secret@127.0.0.1:invalid/noodlekb_test",
    "postgresql+psycopg://example:synthetic-secret@remote.invalid/noodlekb_test",
    "postgresql+psycopg://example:synthetic-secret@127.0.0.1/noodlekb_dev",
    "postgresql+psycopg://example:synthetic-secret@127.0.0.1/latest",
    "postgresql+psycopg://example:synthetic-secret@127.0.0.1/noodlekb_test?options=outside",
    "postgresql://example:synthetic-secret@127.0.0.1/noodlekb_test",
])
def test_unsafe_urls_are_rejected_without_echoing_credentials(url):
    with pytest.raises(ValueError) as caught:
        checked_test_database(url, {})
    assert "synthetic-secret" not in str(caught.value)


@pytest.mark.parametrize(("host", "address"), [("localhost", "127.0.0.1"), ("127.0.0.1", "127.0.0.1"), ("[::1]", "::1")])
def test_safe_connection_pins_address_port_and_schema(host, address):
    config = checked_test_database("postgresql+psycopg://example:synthetic@" + host + "/noodlekb_test", {})
    assert config.url.port == 5432
    assert config.connect_args("public") == {
        "hostaddr": address, "port": 5432, "options": "-csearch_path=public",
    }
    assert "synthetic" not in repr(config)


def test_explicit_url_host_and_database_are_not_overridden_by_ordinary_defaults():
    config = checked_test_database(TEST_URL, {
        "PGHOST": "remote.invalid", "PGDATABASE": "noodlekb_dev",
        "PGHOSTADDR": "127.0.0.1", "PGPORT": "5432",
    })
    assert config.url.host == "127.0.0.1"
    assert config.url.database == "noodlekb_test"
    schema = "g1test_" + "0" * 32
    assert config.connect_args(schema)["options"] == "-csearch_path=" + schema


@pytest.mark.parametrize("schema", ["public,other", "other", "g1test_invalid", "g2eval_" + "x" * 32])
def test_schema_arguments_are_limited_to_owned_generated_names(schema):
    with pytest.raises(ValueError):
        checked_test_database(TEST_URL, {}).connect_args(schema)


def prepare_migration_context(monkeypatch, connection):
    configured, migrated = [], []
    monkeypatch.setattr(context, "config", SimpleNamespace(attributes={"connection": connection}), raising=False)
    monkeypatch.setattr(context, "is_offline_mode", lambda: False)
    monkeypatch.setattr(context, "configure", lambda **kwargs: configured.append(kwargs["connection"]))
    monkeypatch.setattr(context, "run_migrations", lambda: migrated.append(True))

    @contextmanager
    def begin_transaction():
        yield

    monkeypatch.setattr(context, "begin_transaction", begin_transaction)
    return configured, migrated


def run_migration_entry():
    runpy.run_path(str(Path(__file__).resolve().parents[1] / "alembic/env.py"))


def test_alembic_uses_supplied_connection_without_new_engine_or_database_environment(monkeypatch):
    supplied = object()
    configured, migrated = prepare_migration_context(monkeypatch, supplied)
    monkeypatch.delenv("NOODLE_DATABASE_URL", raising=False)

    def unexpected_engine(*args, **kwargs):
        raise AssertionError("Migration must reuse the validated connection")

    monkeypatch.setattr(sqlalchemy, "create_engine", unexpected_engine)
    run_migration_entry()
    assert configured == [supplied]
    assert migrated == [True]


def test_standalone_migration_keeps_development_url_entry(monkeypatch):
    configured, migrated = prepare_migration_context(monkeypatch, None)
    supplied = object()
    disposed = []

    class Engine:
        @contextmanager
        def connect(self):
            yield supplied

        def dispose(self):
            disposed.append(True)

    calls = []

    def create_engine(url, **kwargs):
        calls.append(url)
        return Engine()

    development_url = "postgresql+psycopg://example:synthetic@127.0.0.1/noodlekb_dev"
    monkeypatch.setenv("NOODLE_DATABASE_URL", development_url)
    monkeypatch.setattr(sqlalchemy, "create_engine", create_engine)
    run_migration_entry()
    assert calls == [development_url]
    assert configured == [supplied]
    assert migrated == disposed == [True]
