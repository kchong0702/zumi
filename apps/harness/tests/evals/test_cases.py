import mlflow
from langchain_core.messages import AIMessage

from src.core.config import get_settings
from src.evals.cases import GRID, EvalCase, draft_grid, load_cases, seed_cases
from tests.conftest import ScriptedChatModel


def _drafted(question: str) -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[
            {
                "name": "_Draft",
                "args": {
                    "question": question,
                    "must_say": ["A pod runs containers."],
                    "must_not_say": ["A pod is a VM."],
                },
                "id": "draft",
            }
        ],
    )


async def test_the_grid_drafts_one_case_for_each_of_its_20_cells():
    model = ScriptedChatModel(replies=[_drafted(f"Question {n}?") for n in range(20)])

    cases = await draft_grid(lambda: model)

    assert len(GRID) == 20
    assert [case.case_id for case in cases[:2]] == [
        "grid-answer-quick-new",
        "grid-answer-quick-known",
    ]
    assert (cases[-1].case_id, cases[-1].question) == (
        "grid-experiment-deep-known",
        "Question 19?",
    )
    assert cases[0].must_say == ("A pod runs containers.",)
    assert "What the learner wants back: wiki note" in model.requests[4][0].text


def test_seeded_cases_load_back_from_the_mlflow_dataset(mlflow_experiment: str):
    settings = get_settings()
    mlflow.set_tracking_uri(settings.mlflow_tracking_uri)
    mlflow.set_experiment(mlflow_experiment)
    borrowed = EvalCase(
        case_id="drb-1",
        question="Compare the main Raft and Paxos variants.",
        mode="deep",
        must_say=("Raft elects a leader.",),
        forbidden_sources=("https://deepresearch-bench.example/",),
        weekly=True,
        origin="deepresearch-bench",
    )
    grid = EvalCase(
        case_id="grid-answer-quick-new", question="What is a pod?", mode="quick"
    )

    assert seed_cases(settings, [grid, borrowed]) == 2
    assert seed_cases(settings, [grid]) == 1

    assert load_cases(settings) == [borrowed, grid]
