import asyncio
from logging.config import fileConfig
from typing import Literal

from alembic import context
from alembic.autogenerate.api import AutogenContext
from sqlalchemy import text
from sqlalchemy.engine import Connection

from src.core.config import get_settings
from src.db import models  # noqa: F401
from src.db.base import Base, EnumText
from src.db.engine import create_engine

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata

settings = get_settings().database


def _include_name(name, type_, parent_names) -> bool:
    """Only manage the harness's own tables; LangGraph creates its own"""
    return type_ != "table" or name in target_metadata.tables


def _render_item(
    type_: str, obj: object, autogen_context: AutogenContext
) -> str | Literal[False]:
    """Write an EnumText column as the plain type it stores"""
    if type_ == "type" and isinstance(obj, EnumText):
        return "sa.Text()"
    return False


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode, emitting SQL to the script output"""
    url = settings.url.get_secret_value()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        include_name=_include_name,
        render_item=_render_item,
        version_table_schema=settings.schema_name,
    )

    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    """Under a lock, create the harness's schema, then run the migrations, keeping their
    version there"""
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        include_name=_include_name,
        render_item=_render_item,
        version_table_schema=settings.schema_name,
    )

    with context.begin_transaction():
        connection.execute(text("SELECT pg_advisory_xact_lock(10000);"))
        connection.execute(
            text(f'CREATE SCHEMA IF NOT EXISTS "{settings.schema_name}"')
        )
        context.run_migrations()


async def run_async_migrations() -> None:
    """Create the harness's engine, whose search path is its schema, and associate
    a connection with the context"""
    connectable = create_engine(settings)

    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)

    await connectable.dispose()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode."""
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
