from uuid import UUID

from langgraph.store.base import BaseStore
from x0_guardrail import Mode


async def get_approval_mode(store: BaseStore, user_id: UUID) -> Mode:
    """When the user wants to be asked first, auto until they set it"""
    item = await store.aget(("users", str(user_id), "preferences"), "approval_mode")
    return Mode.auto if item is None else Mode(item.value["value"])


async def set_approval_mode(store: BaseStore, user_id: UUID, mode: Mode) -> None:
    """Saves when the user wants to be asked first"""
    await store.aput(
        ("users", str(user_id), "preferences"), "approval_mode", {"value": mode}
    )


async def list_always_allowed(store: BaseStore, user_id: UUID) -> list[str]:
    """The tools the user always allows"""
    items = await store.asearch(("users", str(user_id), "always_allowed"), limit=1000)
    return sorted(item.key for item in items)


async def always_allow(store: BaseStore, user_id: UUID, tool: str) -> None:
    """Allows every later call of the tool"""
    await store.aput(("users", str(user_id), "always_allowed"), tool, {"allowed": True})


async def stop_always_allowing(store: BaseStore, user_id: UUID, tool: str) -> None:
    """Asks the user about the tool again"""
    await store.adelete(("users", str(user_id), "always_allowed"), tool)
