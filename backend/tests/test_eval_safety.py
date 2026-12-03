"""The public eval runner must reject connection overrides before any database call."""

import importlib.util
from pathlib import Path

import pytest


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
    assert options == {"connect_args": {"options": "-csearch_path=public"}}
