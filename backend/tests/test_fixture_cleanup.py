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

    def dispose(self):
        self.disposed = True


def prepare(monkeypatch, admin, migration_error=False):
    engine = EngineDouble()
    engines = iter((admin, engine))
    monkeypatch.setenv("NOODLE_TEST_DATABASE_URL", "postgresql+psycopg://fixture-test")
    monkeypatch.setattr(fixtures, "create_engine", lambda *args, **kwargs: next(engines))

    def upgrade(*args):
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
