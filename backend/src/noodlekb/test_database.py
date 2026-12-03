"""Small, explicit connection boundary for disposable PostgreSQL tests only.

Application/development connections keep their existing configuration. Tests and
public evaluations must not inherit a remote address or a hidden service profile.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
import os
import re

from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError


@dataclass(frozen=True)
class TestDatabaseConfig:
    url: URL = field(repr=False)
    hostaddr: str
    port: int

    def connect_args(self, schema: str) -> dict:
        if schema != "public" and not re.fullmatch(r"(?:g1test_|g2eval_)[0-9a-f]{32}", schema):
            raise ValueError("Tests may use public or their own generated test schema only")
        # Explicit driver arguments prevent libpq from filling these from PG* defaults.
        return {"hostaddr": self.hostaddr, "port": self.port, "options": "-csearch_path=" + schema}


def checked_test_database(raw_url: str | URL, environ: Mapping[str, str] | None = None) -> TestDatabaseConfig:
    """Validate before engine creation; errors deliberately omit the raw URL."""
    try:
        url = make_url(raw_url)
        port = url.port if url.port is not None else 5432
    except (TypeError, ValueError, ArgumentError):
        # SQLAlchemy parsing errors can embed passwords; expose only a fixed message.
        raise ValueError("NOODLE_TEST_DATABASE_URL must be a valid local test database URL") from None
    if (url.query or url.drivername != "postgresql+psycopg"
            or url.host not in {"localhost", "127.0.0.1", "::1"}
            or not url.database or not re.search(r"(?:^|[_-])test(?:$|[_-])", url.database.lower())
            or url.database.lower() == "noodlekb_dev" or not 1 <= port <= 65535):
        raise ValueError("Use an explicitly named local test database without URL query parameters")
    hostaddr = "::1" if url.host == "::1" else "127.0.0.1"
    environment = os.environ if environ is None else environ
    # Explicit URL host/db already override PGHOST/PGDATABASE. Independent hostaddr
    # and omitted ports do not, and PGSERVICE can fill additional hidden settings.
    if environment.get("PGHOSTADDR") and environment["PGHOSTADDR"] != hostaddr:
        raise ValueError("PGHOSTADDR conflicts with the local test address")
    if environment.get("PGPORT") and environment["PGPORT"] != str(port):
        raise ValueError("PGPORT conflicts with the explicit test port")
    for key in ("PGSERVICE", "PGOPTIONS"):
        if environment.get(key):
            raise ValueError(key + " must be unset for isolated test connections")
    return TestDatabaseConfig(url.set(port=port), hostaddr, port)
