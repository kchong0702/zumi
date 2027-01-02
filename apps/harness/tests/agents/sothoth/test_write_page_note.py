from typing import Any, override

import httpx
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatResult
from structlog.testing import capture_logs

from src.agents.sothoth.tools.write_page_note import write_page_note
from tests.conftest import ScriptedChatModel


class _DownModel(ScriptedChatModel):
    @override
    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        raise httpx.ConnectError("the gateway is down")


async def test_a_page_note_is_the_models_note_on_the_page_as_data():
    model = ScriptedChatModel(replies=[AIMessage("Covers pods.")])

    note = await write_page_note(lambda: model, "A pod runs containers.")

    assert note == "Covers pods."
    assert "<page untrusted>\nA pod runs containers.\n</page>" in (
        model.requests[0][0].text
    )


async def test_a_page_note_the_model_fails_to_write_is_none_and_logged():
    with capture_logs() as logs:
        note = await write_page_note(
            lambda: _DownModel(replies=[]), "A pod runs containers."
        )

    assert note is None
    assert [log["event"] for log in logs] == ["a page note couldn't be written"]


async def test_an_empty_page_note_is_none_and_logged():
    with capture_logs() as logs:
        note = await write_page_note(
            lambda: ScriptedChatModel(replies=[AIMessage("  \n")]),
            "A pod runs containers.",
        )

    assert note is None
    assert [log["event"] for log in logs] == ["a page note came back empty"]
