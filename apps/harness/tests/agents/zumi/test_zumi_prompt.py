from pathlib import Path

import pytest

from src.agents import zumi
from src.agents.prompt import read_prompt
from src.agents.sothoth.completion_gate import NOTICE, TOO_LONG, UNVERIFIED
from src.agents.sothoth.wiki_middleware import NOTES_UNSAVED


@pytest.mark.parametrize("notice", [NOTICE, UNVERIFIED, TOO_LONG, NOTES_UNSAVED])
def test_zumis_prompt_names_every_notice_the_research_agent_writes(notice: str):
    assert notice in read_prompt(Path(zumi.__file__).with_name("system.md"))
