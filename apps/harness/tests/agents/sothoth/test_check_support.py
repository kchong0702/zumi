import os

import pytest
from langchain_core.messages import HumanMessage

from src.agents.sothoth.check_support import check_support
from src.clients.llm_providers import llm_provider
from src.core.config import get_settings
from tests.conftest import ScriptedChatModel, support_verdict

SOURCE = "src_7f3a9c2e81b4"


async def test_the_support_check_reads_the_claim_and_only_the_lines_it_cites():
    model = ScriptedChatModel(
        replies=[support_verdict("unsupported", "The lines don't say Mars.")]
    )

    verdict = await check_support(
        lambda: model,
        f"The first pod ran on Mars [{SOURCE}:3].",
        [f"[{SOURCE}:3] Dr. Smith wrote the first one in 2015!"],
    )

    assert (verdict.verdict, verdict.reason) == (
        "unsupported",
        "The lines don't say Mars.",
    )
    [asked] = model.requests
    [prompt] = asked
    assert isinstance(prompt, HumanMessage)
    assert (
        f"<sentence untrusted>\nThe first pod ran on Mars [{SOURCE}:3].\n</sentence>"
        in prompt.text
    )
    assert (
        f"<lines untrusted>\n[{SOURCE}:3] Dr. Smith wrote the first one in 2015!\n"
        "</lines>" in prompt.text
    )
    assert model.offered_tools == [{"SupportVerdict"}]


@pytest.mark.skipif(
    not os.environ.get("ZUMI_HARNESS_TEST_LIVE_MODELS"),
    reason="ZUMI_HARNESS_TEST_LIVE_MODELS is not set, so no glm model runs",
)
async def test_the_configured_support_model_tells_supported_from_unsupported():
    settings = get_settings()

    def model():
        return llm_provider(
            settings.completion_gate.support_family,
            settings.completion_gate.support_model,
            reasoning_effort=settings.reasoning_effort,
            max_tokens=settings.max_tokens,
            gateway_url=settings.gateway_url,
            gateway_key=settings.gateway_key,
        )

    lines = [f"[{SOURCE}:2] A pod runs one or more containers."]
    supported = await check_support(
        model, f"A pod runs one or more containers [{SOURCE}:2].", lines
    )
    unsupported = await check_support(
        model, f"A pod always runs exactly five containers [{SOURCE}:2].", lines
    )

    assert (supported.verdict, unsupported.verdict) == ("supported", "unsupported")
