from collections.abc import AsyncIterator

from psycopg import AsyncConnection, sql

from src.core.config import DatabaseSettings
from src.db.engine import psycopg_url
from src.features.runs.enums import RunChannel


async def listen_run_notifications(
    settings: DatabaseSettings, keepalive_s: int
) -> AsyncIterator[tuple[RunChannel, str]]:
    """Each notification on the harness schema's run channels, as its channel and run
    id, on a connection of its own probed every keepalive_s; raises when it fails"""
    async with await AsyncConnection.connect(
        psycopg_url(settings),
        autocommit=True,
        options=f"-c search_path={settings.schema_name}",
        keepalives=1,
        keepalives_idle=keepalive_s,
        keepalives_interval=keepalive_s,
        keepalives_count=3,
    ) as connection:
        schema = await (await connection.execute("SELECT current_schema()")).fetchone()
        channels = {f"{schema[0]}.{channel}": channel for channel in RunChannel}
        for name in channels:
            await connection.execute(sql.SQL("LISTEN {}").format(sql.Identifier(name)))
        async for notification in connection.notifies():
            yield channels[notification.channel], notification.payload
