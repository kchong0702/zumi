import asyncio
import math
from collections.abc import AsyncIterator, Iterable

import structlog
from psycopg import AsyncConnection, sql
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import DatabaseSettings
from src.db.engine import psycopg_url


async def notify(session: AsyncSession, channel: str, payload: str) -> None:
    """Sends payload to every process listening on the harness schema's channel, once
    the session's transaction commits"""
    await session.execute(
        select(
            func.pg_notify(func.concat(func.current_schema(), f".{channel}"), payload)
        )
    )


async def _listen_once(
    settings: DatabaseSettings, channels: Iterable[str], keepalive_s: int
) -> AsyncIterator[tuple[str, str]]:
    """Each notification on channels, as its channel and payload, on a connection of
    its own probed every keepalive_s; raises when it fails"""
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
        names = {f"{schema[0]}.{channel}": channel for channel in channels}
        for name in names:
            await connection.execute(sql.SQL("LISTEN {}").format(sql.Identifier(name)))
        async for notification in connection.notifies():
            yield names[notification.channel], notification.payload


async def listen(
    settings: DatabaseSettings,
    channels: Iterable[str],
    keepalive_s: float,
    max_backoff_s: float,
) -> AsyncIterator[tuple[str, str]]:
    """Each notification on the harness schema's channels, as its channel and payload,
    listening again with backoff up to max_backoff_s after the connection fails"""
    backoff_s = 1.0
    while True:
        try:
            async for notification in _listen_once(
                settings, channels, math.ceil(keepalive_s)
            ):
                backoff_s = 1.0
                yield notification
        except Exception:
            structlog.stdlib.get_logger().exception(
                "listening for notifications failed"
            )
        await asyncio.sleep(backoff_s)
        backoff_s = min(backoff_s * 2, max_backoff_s)
