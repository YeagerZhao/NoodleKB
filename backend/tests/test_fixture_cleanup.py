"""Exercise fixture failure cleanup without connecting to PostgreSQL."""

from contextlib import contextmanager

import pytest

import conftest as fixtures


class AdminDouble:
    def __init__(self, fail_create=False, fail_drop=False):
        self.statements = []
        self.disposed = False
        self.fail_create = fail_create
        self.fail_drop = fail_drop

    @contextmanager
    def begin(self):
        yield self

    def execute(self, statement):
        sql = str(statement)
        self.statements.append(sql)
        if sql.startswith("CREATE") and self.fail_create:
            raise RuntimeError("create failed")
        if sql.startswith("DROP") and self.fail_drop:
            raise RuntimeError("drop failed")

    def dispose(self):
        self.disposed = True


class EngineDouble:
    disposed = False

    @contextmanager
    def connect(self):
        yield self

    def dispose(self):
        self.disposed = True


def prepare(monkeypatch, admin, migration_error=False, check_connection=False):
    for key in ("PGHOSTADDR", "PGPORT", "PGSERVICE", "PGOPTIONS"):
        monkeypatch.delenv(key, raising=False)
    engine = EngineDouble()
    engines = iter((admin, engine))
    monkeypatch.setenv("NOODLE_TEST_DATABASE_URL", "postgresql+psycopg://test:test@127.0.0.1/noodlekb_test")
    monkeypatch.setattr(fixtures, "create_engine", lambda *args, **kwargs: next(engines))

    def upgrade(config, revision):
        if check_connection:
            assert config.attributes.get("connection") is engine
        if migration_error:
            raise RuntimeError("migration failed")

    monkeypatch.setattr(fixtures.command, "upgrade", upgrade)
    return fixtures.database.__wrapped__(monkeypatch), engine


def test_migration_failure_drops_its_schema_and_disposes_admin(monkeypatch):
    admin = AdminDouble()
    database, _ = prepare(monkeypatch, admin, migration_error=True)
    with pytest.raises(RuntimeError, match="migration failed"):
        next(database)
    assert len(admin.statements) == 2
    created_schema = admin.statements[0].split('"')[1]
    assert admin.statements[1] == f'DROP SCHEMA "{created_schema}" CASCADE'
    assert admin.disposed


def test_drop_failure_still_disposes_both_engines(monkeypatch):
    admin = AdminDouble(fail_drop=True)
    database, engine = prepare(monkeypatch, admin)
    assert next(database) is engine
    with pytest.raises(RuntimeError, match="drop failed"):
        database.close()
    assert engine.disposed
    assert admin.disposed


def test_schema_creation_failure_disposes_admin_without_drop(monkeypatch):
    admin = AdminDouble(fail_create=True)
    database, _ = prepare(monkeypatch, admin)
    with pytest.raises(RuntimeError, match="create failed"):
        next(database)
    assert len(admin.statements) == 1
    assert admin.disposed


def test_migration_reuses_the_schema_connection_without_environment_mutation(monkeypatch):
    monkeypatch.setenv("NOODLE_DATABASE_URL", "unchanged-development-setting")
    admin = AdminDouble()
    database, engine = prepare(monkeypatch, admin, check_connection=True)
    assert next(database) is engine
    assert fixtures.os.environ["NOODLE_DATABASE_URL"] == "unchanged-development-setting"
    assert "PGOPTIONS" not in fixtures.os.environ
    database.close()


@pytest.mark.parametrize("query", ["host=remote.invalid", "options=-csearch_path%3Dpublic"])
def test_fixture_rejects_query_parameters_before_engine_creation(monkeypatch, query):
    monkeypatch.setenv("NOODLE_TEST_DATABASE_URL", "postgresql+psycopg://test:test@127.0.0.1/noodlekb_test?" + query)

    def unexpected_engine(*args, **kwargs):
        raise AssertionError("Unvalidated URL reached engine creation")

    monkeypatch.setattr(fixtures, "create_engine", unexpected_engine)
    with pytest.raises(ValueError):
        next(fixtures.database.__wrapped__(monkeypatch))


def test_http_engine_inherits_the_exact_fixture_schema_and_rejects_other_database(monkeypatch):
    from noodlekb import api

    admin = AdminDouble()
    database, engine = prepare(monkeypatch, admin)
    assert next(database) is engine
    calls = []

    def record_engine(url, **kwargs):
        calls.append((url, kwargs))
        return engine

    monkeypatch.setattr(fixtures, "create_engine", record_engine)
    api.create_engine("postgresql+psycopg://test:test@127.0.0.1/noodlekb_test", pool_pre_ping=True)
    assert len(calls) == 1
    url, kwargs = calls[0]
    schema = admin.statements[0].split('"')[1]
    assert kwargs == {"pool_pre_ping": True, "connect_args": {
        "hostaddr": "127.0.0.1", "port": 5432, "options": "-csearch_path=" + schema,
    }}
    with pytest.raises(ValueError, match="same test database"):
        api.create_engine("postgresql+psycopg://test:test@127.0.0.1/another_test")
    assert len(calls) == 1
    database.close()
