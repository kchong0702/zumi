from pathlib import Path

import pytest

from src.agents import zumi
from src.agents.prompt import read_prompt
from src.agents.sothoth.checks.completion_gate import NOTICE, TOO_LONG, UNVERIFIED
from src.agents.sothoth.middlewares.spend_limit_middleware import (
    RUN_SPEND_REACHED,
    SPEND_REACHED,
)
from src.agents.sothoth.middlewares.wiki_middleware import NOTES_UNSAVED
from src.agents.zumi.tools import QUIZ_WRITTEN


@pytest.mark.parametrize(
    "notice",
    [NOTICE, UNVERIFIED, TOO_LONG, NOTES_UNSAVED, SPEND_REACHED, RUN_SPEND_REACHED],
)
def test_zumis_prompt_names_every_notice_the_research_agent_writes(notice: str):
    assert notice in read_prompt(Path(zumi.__file__).with_name("prompts") / "system.md")


def test_zumis_prompt_names_how_a_quiz_the_research_agent_wrote_starts():
    assert QUIZ_WRITTEN in read_prompt(
        Path(zumi.__file__).with_name("prompts") / "research.md"
    )
