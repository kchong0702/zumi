import base64
import hashlib

import pytest
from langchain.agents import create_agent
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_openai import ChatOpenAI

from src.agents.middlewares import AssetImageMiddleware
from src.core.config import PicturesSettings
from tests.conftest import ScriptedChatModel
from tests.infrastructure.sources.test_reader import Uploads

FIRST = b"\x89PNG first"
SECOND = b"\x89PNG second"
DELETED = "0" * 64


def _sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _attached(content: bytes) -> dict[str, str]:
    return {"type": "image", "file_id": _sha256(content), "mime_type": "image/png"}


def _image(content: bytes) -> dict[str, str]:
    return {
        "type": "image",
        "base64": base64.b64encode(content).decode(),
        "mime_type": "image/png",
    }


async def _asked(
    messages: list[BaseMessage], uploads: Uploads, max_shown: int = 10
) -> tuple[list[BaseMessage], list[BaseMessage]]:
    """The messages the model was asked with and those the agent keeps"""
    model = ScriptedChatModel(replies=[AIMessage("A cat.")])
    agent = create_agent(
        model,
        middleware=[
            AssetImageMiddleware(uploads, PicturesSettings(max_shown=max_shown))
        ],
    )
    state = await agent.ainvoke({"messages": messages})
    return model.requests[0], state["messages"]


async def test_the_model_sees_an_attached_picture_and_the_thread_keeps_its_block():
    text = {"type": "text", "text": "What is this?"}
    uploads = Uploads({_sha256(FIRST): ("image/png", FIRST)})

    asked, kept = await _asked([HumanMessage([text, _attached(FIRST)])], uploads)

    assert asked[0].content == [text, _image(FIRST)]
    assert kept[0].content == [text, _attached(FIRST)]
    assert uploads.asked == [(_sha256(FIRST), 3_000_000)]


async def test_only_the_newest_pictures_are_shown_and_older_ones_are_left_out():
    uploads = Uploads(
        {
            _sha256(FIRST): ("image/png", FIRST),
            _sha256(SECOND): ("image/png", SECOND),
        }
    )

    asked, _ = await _asked(
        [
            HumanMessage([_attached(FIRST)]),
            AIMessage("A cat."),
            HumanMessage([_attached(SECOND)]),
            AIMessage("A dog."),
            HumanMessage("Which is bigger?"),
        ],
        uploads,
        max_shown=1,
    )

    assert asked[0].content == []
    assert asked[2].content == [_image(SECOND)]
    assert asked[4].content == "Which is bigger?"


async def test_a_picture_that_cannot_be_shown_says_why():
    page = _sha256(b"<p>Pods</p>")
    uploads = Uploads({page: ("text/html", b"<p>Pods</p>")})

    asked, _ = await _asked(
        [
            HumanMessage(
                [
                    {"type": "image", "file_id": DELETED, "mime_type": "image/png"},
                    {"type": "image", "file_id": page, "mime_type": "image/png"},
                ]
            )
        ],
        uploads,
    )

    assert asked[0].content == [
        {
            "type": "text",
            "text": f"This picture can't be shown: asset:{DELETED} isn't a file this "
            "user uploaded",
        },
        {"type": "text", "text": f"asset:{page} isn't a picture"},
    ]


async def test_without_the_zumi_api_a_picture_says_it_cant_be_shown():
    model = ScriptedChatModel(replies=[AIMessage("I can't see it.")])
    agent = create_agent(
        model, middleware=[AssetImageMiddleware(None, PicturesSettings())]
    )

    await agent.ainvoke({"messages": [HumanMessage([_attached(FIRST)])]})

    assert model.requests[0][0].content == [
        {
            "type": "text",
            "text": "This picture can't be shown: there is no Zumi API to read it from",
        }
    ]


async def test_text_that_names_a_picture_is_never_fetched():
    uploads = Uploads({})
    messages = [
        HumanMessage(f"![slides.png](asset:{_sha256(FIRST)})"),
        AIMessage(f"asset:{_sha256(SECOND)}"),
        HumanMessage("And now?"),
    ]

    asked, _ = await _asked(messages, uploads)

    assert [message.content for message in asked] == [
        message.content for message in messages
    ]
    assert uploads.asked == []


@pytest.mark.parametrize("responses", [True, False])
async def test_openai_is_sent_the_picture_itself(responses: bool):
    uploads = Uploads({_sha256(FIRST): ("image/png", FIRST)})
    asked, _ = await _asked([HumanMessage([_attached(FIRST)])], uploads)
    model = ChatOpenAI(model="gpt-6-luna", api_key="key", use_responses_api=responses)

    payload = model._get_request_payload(asked)

    [message] = payload["input" if responses else "messages"]
    url = f"data:image/png;base64,{base64.b64encode(FIRST).decode()}"
    assert message["content"][0] == (
        {"type": "input_image", "image_url": url}
        if responses
        else {"type": "image_url", "image_url": {"url": url}}
    )
