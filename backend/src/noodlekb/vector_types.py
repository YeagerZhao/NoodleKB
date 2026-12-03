"""Locate pgvector's type without widening the application's table search path."""

from pgvector.sqlalchemy import Vector


class PublicVector(Vector):
    """Keep pgvector's processors/operators; only qualify the extension type."""

    cache_ok = True

    def get_col_spec(self, **kwargs):
        return "public." + super().get_col_spec(**kwargs)
