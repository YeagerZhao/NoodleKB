"""Default server access logs keep routes/status but omit private search input."""
import logging

from uvicorn.logging import AccessFormatter

from noodlekb.api import create_app
from noodlekb.settings import Settings


def test_default_app_redacts_query_from_actual_access_record(tmp_path):
    (tmp_path / "knowledge").mkdir()
    settings = Settings(database_url="postgresql+psycopg://test:test@127.0.0.1/test", knowledge_root=tmp_path / "knowledge", data_root=tmp_path / "data", owner_key="test-owner-" * 4)
    app = create_app(settings)
    scope = {"path": "/v1/search", "query_string": b"query=SYNTHETIC_PRIVATE_SENTENCE&prefix=SYNTHETIC_PRIVATE_FOLDER"}
    target = scope["path"] + "?" + scope["query_string"].decode()
    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 1, '%s - "%s %s HTTP/%s" %d', ("127.0.0.1:1234", "GET", target, "1.1", 200), None)
    logger = logging.getLogger("uvicorn.access")
    assert logger.filter(record)
    rendered = AccessFormatter('%(request_line)s %(status_code)s', use_colors=False).format(record)
    assert "GET /v1/search HTTP/1.1" in rendered
    assert "200" in rendered
    assert "SYNTHETIC_PRIVATE" not in rendered
    assert scope["query_string"].startswith(b"query=SYNTHETIC_PRIVATE_SENTENCE")
    assert app is not None


def test_access_filter_install_is_idempotent():
    from noodlekb.access_logging import install_access_log_filter
    logger = logging.getLogger("uvicorn.access")
    install_access_log_filter()
    before = len(logger.filters)
    install_access_log_filter()
    assert len(logger.filters) == before
