"""The public eval runner must reject connection overrides before any database call."""

import importlib.util
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_connection_environment(monkeypatch):
    for key in ("PGHOSTADDR", "PGPORT", "PGSERVICE", "PGOPTIONS"):
        monkeypatch.delenv(key, raising=False)


@pytest.fixture
def runner():
    path = Path(__file__).resolve().parents[2] / "scripts/evaluate_lexical.py"
    spec = importlib.util.spec_from_file_location("eval_runner_safety", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("query", [
    "host=remote.invalid",
    "hostaddr=192.0.2.1",
    "dbname=noodlekb_dev",
    "service=outside_profile",
    "options=-csearch_path%3Dpublic",
])
def test_query_overrides_are_rejected_before_engine_creation(runner, monkeypatch, query):
    monkeypatch.setenv("NOODLE_TEST_DATABASE_URL", "postgresql+psycopg://test:test@127.0.0.1/noodlekb_test?" + query)
    calls = []

    def unexpected_engine(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("Invalid URL reached database engine creation")

    monkeypatch.setattr(runner, "create_engine", unexpected_engine)
    with pytest.raises(ValueError):
        with runner.evaluation_service():
            pytest.fail("Invalid URL reached a running service")
    assert calls == []


def test_development_database_is_rejected_and_plain_test_url_reaches_engine(runner, monkeypatch):
    calls = []

    class ReachedEngine(Exception):
        pass

    def record_engine(url, **kwargs):
        calls.append((url, kwargs))
        raise ReachedEngine

    monkeypatch.setattr(runner, "create_engine", record_engine)
    monkeypatch.setenv("NOODLE_TEST_DATABASE_URL", "postgresql+psycopg://test:test@127.0.0.1/noodlekb_dev")
    with pytest.raises(ValueError):
        with runner.evaluation_service():
            pytest.fail("Development database reached a running service")
    assert calls == []
    monkeypatch.setenv("NOODLE_TEST_DATABASE_URL", "postgresql+psycopg://test:test@127.0.0.1/noodlekb_test")
    with pytest.raises(ReachedEngine):
        with runner.evaluation_service():
            pytest.fail("The fake engine must stop before connecting")
    assert len(calls) == 1
    url, options = calls[0]
    assert (url.host, url.database, dict(url.query)) == ("127.0.0.1", "noodlekb_test", {})
    assert url.port == 5432
    assert options == {"connect_args": {"hostaddr": "127.0.0.1", "port": 5432, "options": "-csearch_path=public"}}


@pytest.mark.parametrize(("key", "value"), [
    ("PGHOSTADDR", "192.0.2.1"),
    ("PGPORT", "6543"),
    ("PGSERVICE", "outside_profile"),
    ("PGOPTIONS", "-csearch_path=public"),
])
def test_conflicting_environment_is_rejected_before_engine_creation(runner, monkeypatch, key, value):
    monkeypatch.setenv("NOODLE_TEST_DATABASE_URL", "postgresql+psycopg://test:test@127.0.0.1/noodlekb_test")
    monkeypatch.setenv(key, value)
    calls = []

    def unexpected_engine(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("Conflicting environment reached engine creation")

    monkeypatch.setattr(runner, "create_engine", unexpected_engine)
    with pytest.raises(ValueError, match=key):
        with runner.evaluation_service():
            pytest.fail("Conflicting environment reached a running service")
    assert calls == []


def test_eval_migration_reuses_schema_connection_and_always_cleans_up(runner, monkeypatch):
    from contextlib import contextmanager

    monkeypatch.setenv("NOODLE_TEST_DATABASE_URL", "postgresql+psycopg://test:test@127.0.0.1/noodlekb_test")
    monkeypatch.setenv("NOODLE_DATABASE_URL", "unchanged-development-setting")
    engines = []

    class Engine:
        def __init__(self):
            self.statements, self.disposed = [], False

        @contextmanager
        def begin(self):
            yield self

        @contextmanager
        def connect(self):
            yield self

        def execute(self, statement):
            self.statements.append(str(statement))

        def dispose(self):
            self.disposed = True

    def create_engine(url, **kwargs):
        engine = Engine()
        engines.append(engine)
        return engine

    class ReachedMigration(Exception):
        pass

    def upgrade(config, revision):
        assert config.attributes["connection"] is engines[1]
        assert runner.os.environ["NOODLE_DATABASE_URL"] == "unchanged-development-setting"
        assert "PGOPTIONS" not in runner.os.environ
        raise ReachedMigration

    monkeypatch.setattr(runner, "create_engine", create_engine)
    monkeypatch.setattr(runner.command, "upgrade", upgrade)
    with pytest.raises(ReachedMigration):
        with runner.evaluation_service():
            pytest.fail("The fake migration must stop before service startup")
    assert len(engines) == 2 and all(engine.disposed for engine in engines)
    statements = engines[0].statements
    schema = statements[0].split('"')[1]
    assert schema.startswith("g2eval_")
    assert statements == [f'CREATE SCHEMA "{schema}"', f'DROP SCHEMA "{schema}" CASCADE']
