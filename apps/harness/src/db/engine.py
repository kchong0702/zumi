import psycopg
from sqlalchemy import exc, make_url
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from src.core.config import DatabaseSettings

BRIEF_DATABASE_ERRORS = (
    exc.OperationalError,
    exc.InterfaceError,
    exc.TimeoutError,
    psycopg.OperationalError,
)
"""The errors a dropped connection or a full pool raise, which a retry can get past"""


def create_engine(settings: DatabaseSettings) -> AsyncEngine:
    """An async SQLAlchemy engine for the harness's own tables, working in its
    schema"""
    return create_async_engine(
        settings.url.get_secret_value(),
        pool_size=settings.pool_size,
        connect_args={"options": f"-c search_path={settings.schema_name} -c jit=off"},
    )


def psycopg_url(settings: DatabaseSettings) -> str:
    """The database URL in the form psycopg itself takes"""
    return (
        make_url(settings.url.get_secret_value())
        .set(drivername="postgresql")
        .render_as_string(hide_password=False)
    )
