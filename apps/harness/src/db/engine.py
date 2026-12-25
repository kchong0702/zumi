from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from src.core.config import DatabaseSettings


def create_engine(settings: DatabaseSettings) -> AsyncEngine:
    """An async SQLAlchemy engine for the harness's own tables, working in its
    schema"""
    return create_async_engine(
        settings.url.get_secret_value(),
        pool_size=settings.pool_size,
        connect_args={"options": f"-c search_path={settings.schema_name}"},
    )
