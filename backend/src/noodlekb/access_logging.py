"""Keep Uvicorn access routes and status without recording query parameters."""
import logging


class QuerylessAccessFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # Uvicorn's h11/httptools access record: peer, method, target, HTTP, status.
        # Drop unknown record shapes rather than risk logging an unredacted target.
        if not isinstance(record.args, tuple) or len(record.args) != 5:
            return False
        peer, method, target, version, status = record.args
        if not isinstance(target, str):
            return False
        record.args = (peer, method, target.split("?", 1)[0], version, status)
        return True


def install_access_log_filter() -> None:
    logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(item, QuerylessAccessFilter) for item in logger.filters):
        logger.addFilter(QuerylessAccessFilter())
