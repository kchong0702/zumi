from collections.abc import Callable, Iterable
from functools import cache
from itertools import product
from pathlib import Path
from string import Template
from typing import Literal

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage
from mlflow.genai import datasets
from pydantic import BaseModel, ConfigDict, Field

from src.agents.prompt import read_prompt
from src.core.config import Settings
from src.evals.judges import PROMPTS

Output = Literal["answer", "wiki_note", "diagram", "quiz", "experiment"]
"""What the user asks the research agent for"""

Mode = Literal["quick", "deep"]
"""How the research agent researches: Zumi's research or deep_research mode"""

Knows = Literal["new", "known"]
"""Whether the user already knows the topic"""


class EvalCase(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    case_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]*$")
    """The case's name, unique in the dataset"""

    question: str
    """What the eval user asks Zumi"""

    mode: Mode
    """How the research agent researches it"""

    output: Output = "answer"
    """What the question asks for"""

    knows: Knows = "new"
    """Whether the question says the user knows the topic"""

    must_say: tuple[str, ...] = ()
    """Points a passing answer says, each judged on its own"""

    must_not_say: tuple[str, ...] = ()
    """Mistakes a passing answer doesn't say, each judged on its own"""

    forbidden_sources: tuple[str, ...] = ()
    """Address prefixes the research agent mustn't fetch, such as a borrowed
    benchmark's own page; a trial that fetches one fails"""

    weekly: bool = False
    """Whether the weekly rerun runs the case"""

    origin: str = "grid"
    """Where the case came from: grid, the user, or the benchmark it was borrowed from"""


class _Draft(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    question: str
    """The learner's question"""

    must_say: list[str]
    """Up to three points a good answer must say"""

    must_not_say: list[str]
    """Up to two mistakes a good answer must not say"""


GRID: tuple[tuple[Output, Mode, Knows], ...] = tuple(
    product(
        ("answer", "wiki_note", "diagram", "quiz", "experiment"),
        ("quick", "deep"),
        ("new", "known"),
    )
)
"""Every cell of the grid: output by mode by what the user knows"""


@cache
def _draft_prompt() -> Template:
    """What the drafting model is asked to draft a cell's case with"""
    return Template(read_prompt(PROMPTS / "draft_case.md"))


async def draft_grid(model: Callable[[], BaseChatModel]) -> list[EvalCase]:
    """One case for each cell of the grid, drafted by a new chat model from model"""
    drafted: list[EvalCase] = []
    for output, mode, knows in GRID:
        draft = _Draft.model_validate(
            await model()
            .with_structured_output(_Draft, method="function_calling")
            .ainvoke(
                [
                    HumanMessage(
                        _draft_prompt().substitute(
                            output=output.replace("_", " "), mode=mode, knows=knows
                        )
                    )
                ]
            )
        )
        drafted.append(
            EvalCase(
                case_id=f"grid-{output}-{mode}-{knows}".replace("_", "-"),
                question=draft.question,
                mode=mode,
                output=output,
                knows=knows,
                must_say=tuple(draft.must_say),
                must_not_say=tuple(draft.must_not_say),
            )
        )
    return drafted


def read_cases(path: Path) -> list[EvalCase]:
    """The cases of a JSON Lines file, one case a line"""
    return [
        EvalCase.model_validate_json(line)
        for line in path.read_text().splitlines()
        if line.strip()
    ]


def seed_cases(settings: Settings, cases: Iterable[EvalCase]) -> int:
    """Adds cases to the evaluation dataset, made in the current experiment on first
    use, or updates the ones of the same question; how many it was given"""
    found = datasets.search_datasets(filter_string=f"name = '{settings.evals.dataset}'")
    dataset = (
        found[0] if found else datasets.create_dataset(name=settings.evals.dataset)
    )
    records = [
        {
            "inputs": {"question": case.question, "mode": case.mode},
            "expectations": {
                "must_say": list(case.must_say),
                "must_not_say": list(case.must_not_say),
                "forbidden_sources": list(case.forbidden_sources),
            },
            "tags": {
                "case_id": case.case_id,
                "output": case.output,
                "knows": case.knows,
                "weekly": str(case.weekly).lower(),
                "origin": case.origin,
            },
        }
        for case in cases
    ]
    dataset.merge_records(records)
    return len(records)


def load_cases(settings: Settings) -> list[EvalCase]:
    """Every case in the evaluation dataset, in case_id order, leaving out the tags
    MLflow adds"""
    records = datasets.get_dataset(name=settings.evals.dataset).to_df()
    return sorted(
        (
            EvalCase.model_validate(
                {
                    **inputs,
                    **expectations,
                    **{
                        key: value
                        for key, value in tags.items()
                        if not key.startswith("mlflow.")
                    },
                }
            )
            for inputs, expectations, tags in zip(
                records["inputs"], records["expectations"], records["tags"], strict=True
            )
        ),
        key=lambda case: case.case_id,
    )
