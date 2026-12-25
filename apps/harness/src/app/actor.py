from contextvars import ContextVar
from uuid import UUID

SYSTEM_ACTOR = "system"
"""Who the harness writes as when it works for no user"""

_actor: ContextVar[str] = ContextVar("actor", default=SYSTEM_ACTOR)
"""Who the current request or task writes as"""


def user_actor(user_id: UUID) -> str:
    """The actor string for a user"""
    return f"user:{user_id}"


def set_actor(actor: str) -> None:
    """Writes as this actor for the rest of the current request or task"""
    _actor.set(actor)


def current_actor() -> str:
    """Who the current request or task writes as"""
    return _actor.get()
