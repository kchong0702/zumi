from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from src.core.config import DatabaseSettings


def create_engine(settings: DatabaseSettings, pool_size: int) -> AsyncEngine:
    """An async SQLAlchemy engine for the harness's own tables, working in its
    schema and keeping pool_size connections open"""
    return create_async_engine(
        settings.url.get_secret_value(),
        pool_size=pool_size,
        connect_args={"options": f"-c search_path={settings.schema_name}"},
    )
