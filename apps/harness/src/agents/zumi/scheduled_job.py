from functools import cache
from pathlib import Path
from string import Template

from src.agents.prompt import read_prompt


@cache
def _job_prompt() -> Template:
    """What a due job's message says around the job"""
    return Template(read_prompt(Path(__file__).parent / "prompts/scheduled_job.md"))


def scheduled_job(task: str) -> str:
    """The message of a run a due job starts, telling the model what to do with task"""
    return _job_prompt().substitute(task=task)
