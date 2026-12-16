"""Migration entry point: the URL comes from the process, never a committed secret."""

import os

from alembic import context
from sqlalchemy import create_engine, pool

from noodlekb.models import Base
from noodlekb import navigation_store as _navigation_store  # noqa: F401
from noodlekb import workbench_chat_store as _workbench_chat_store  # noqa: F401

target_metadata = Base.metadata


def database_url() -> str:
    url = os.environ.get("NOODLE_DATABASE_URL", "")
    if not url.startswith("postgresql+psycopg://"):
        raise ValueError("迁移需要 NOODLE_DATABASE_URL，且必须使用 postgresql+psycopg。")
    return url


def run_migrations_offline() -> None:
    context.configure(
        url=database_url(), target_metadata=target_metadata, literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def migrate_connection(connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    supplied = context.config.attributes.get("connection")
    if supplied is not None:
        # Tests/evaluations own this already validated, schema-bound connection.
        migrate_connection(supplied)
        return
    engine = create_engine(database_url(), poolclass=pool.NullPool)
    try:
        with engine.connect() as connection:
            migrate_connection(connection)
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
