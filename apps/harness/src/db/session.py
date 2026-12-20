from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


def database(request: Request) -> async_sessionmaker[AsyncSession]:
    """Sessions on the harness's tables"""
    return request.app.state.sessions
