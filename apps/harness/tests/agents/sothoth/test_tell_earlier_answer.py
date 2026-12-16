from pathlib import Path

import pytest

from src.agents import sothoth
from src.agents.prompt import read_prompt
from src.agents.sothoth.completion_gate import NOTICE, TOO_LONG, UNVERIFIED


@pytest.mark.parametrize("notice", [NOTICE, UNVERIFIED, TOO_LONG])
@pytest.mark.parametrize(
    "prompt", ["tell_earlier_answer.md", "tell_earlier_answer_save.md"]
)
def test_saving_an_earlier_answer_names_every_notice_of_an_unverified_claim(
    prompt: str, notice: str
):
    assert notice in read_prompt(Path(sothoth.__file__).with_name(prompt))
