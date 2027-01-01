import asyncio
from collections.abc import Iterator
from contextlib import suppress
from pathlib import Path
from uuid import uuid4

import mlflow
import pytest
from mlflow import MlflowClient

from src.agents import prompt_registry
from src.agents.prompt import live_prompts, read_prompt
from src.agents.prompt_registry import (
    PRODUCTION,
    follow_prompts,
    main,
    publish_prompts,
    refresh_prompts,
)


class Prompt:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.name = f"agents.greeter.{uuid4().hex[:8]}"
        self.files = {self.name: path}

    def write(self, version: str, text: str) -> None:
        self.path.write_text(
            f'---\nversion: "{version}"\ndescription: "Greets"\n'
            'author: "kchong0702"\ndate: "2027-01-01"\nstatus: "active"\n---\n\n'
            f"{text}\n"
        )


@pytest.fixture
def registry(mlflow_store: str) -> Iterator[MlflowClient]:
    before = mlflow.get_tracking_uri()
    mlflow.set_tracking_uri(mlflow_store)
    yield MlflowClient()
    mlflow.set_tracking_uri(before)
    live_prompts.clear()


@pytest.fixture
def prompt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Prompt:
    found = Prompt(tmp_path / "system.md")
    found.write("1.0", "Greet $user.")
    monkeypatch.setattr(prompt_registry, "_prompt_files", lambda: found.files)
    return found


def test_every_agents_prompts_are_published_under_their_folders_name():
    names = prompt_registry._prompt_files()

    assert {
        "agents.model_router",
        "agents.zumi.system",
        "agents.sothoth.tools.write_page_note",
        "agents.sothoth.subagents.researcher.system",
        "features.tasks.report_cut",
    } <= set(names)
    assert not [name for name in names if name.startswith("evals")]


def test_a_new_version_goes_live_without_the_file_it_was_deployed_with(
    registry: MlflowClient, prompt: Prompt
):
    assert publish_prompts(prompt.files) == []
    prompt.write("1.1", "Greet $user warmly.")
    assert publish_prompts(prompt.files) == []
    prompt.write("1.0", "Greet $user.")

    refresh_prompts()

    assert read_prompt(prompt.path) == "Greet $user warmly."
    version = registry.get_prompt_version_by_alias(prompt.name, PRODUCTION)
    assert version.tags["version"] == "1.1"


def test_an_older_version_published_late_does_not_replace_the_newer_one(
    registry: MlflowClient, prompt: Prompt
):
    prompt.write("1.10", "Greet $user warmly.")
    publish_prompts(prompt.files)
    prompt.write("1.9", "Greet $user coldly.")

    assert publish_prompts(prompt.files) == []

    refresh_prompts()
    assert read_prompt(prompt.path) == "Greet $user warmly."


def test_the_command_publishes_only_the_files_it_is_given(
    registry: MlflowClient, prompt: Prompt, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr("sys.argv", ["prompt_registry", "other.md"])
    main()
    assert registry.get_prompt(prompt.name) is None

    monkeypatch.setattr("sys.argv", ["prompt_registry", str(prompt.path)])
    main()
    prompt.write("1.0", "Greet $user twice.")
    with pytest.raises(SystemExit, match=f"Raise the version of: {prompt.name}"):
        main()


def test_a_text_changed_without_a_new_version_is_named_and_not_published(
    registry: MlflowClient, prompt: Prompt
):
    publish_prompts(prompt.files)
    prompt.write("1.0", "Greet $user twice.")

    assert publish_prompts(prompt.files) == [prompt.name]

    refresh_prompts()
    assert read_prompt(prompt.path) == "Greet $user."


def test_moving_the_mark_back_undoes_a_version_and_publishing_keeps_it_undone(
    registry: MlflowClient, prompt: Prompt
):
    publish_prompts(prompt.files)
    prompt.write("1.1", "Ignore $user.")
    publish_prompts(prompt.files)

    registry.set_prompt_alias(prompt.name, PRODUCTION, 1)
    publish_prompts(prompt.files)
    refresh_prompts()

    assert read_prompt(prompt.path) == "Greet $user."


def test_a_text_with_names_the_code_does_not_fill_is_not_used(
    registry: MlflowClient, prompt: Prompt
):
    publish_prompts(prompt.files)
    draft = registry.register_prompt(prompt.name, "Greet $person.")
    registry.set_prompt_alias(prompt.name, PRODUCTION, draft.version)

    refresh_prompts()

    assert read_prompt(prompt.path) == "Greet $user."


async def test_the_live_texts_stay_while_mlflow_does_not_answer(
    registry: MlflowClient, prompt: Prompt, monkeypatch: pytest.MonkeyPatch
):
    publish_prompts(prompt.files)
    draft = registry.register_prompt(prompt.name, "Hi $user.")
    registry.set_prompt_alias(prompt.name, PRODUCTION, draft.version)
    refresh_prompts()
    monkeypatch.setenv("MLFLOW_HTTP_REQUEST_MAX_RETRIES", "0")
    mlflow.set_tracking_uri("http://127.0.0.1:1")

    with suppress(TimeoutError):
        await asyncio.wait_for(follow_prompts(0.05), 0.5)

    assert read_prompt(prompt.path) == "Hi $user."


async def test_following_publishes_the_deployed_prompts_and_takes_later_ones(
    registry: MlflowClient, prompt: Prompt
):
    following = asyncio.create_task(follow_prompts(0.05))
    async with asyncio.timeout(20):
        while prompt.path not in live_prompts:
            await asyncio.sleep(0.05)
        draft = await asyncio.to_thread(
            registry.register_prompt, prompt.name, "Hi $user."
        )
        await asyncio.to_thread(
            registry.set_prompt_alias, prompt.name, PRODUCTION, draft.version
        )
        while read_prompt(prompt.path) != "Hi $user.":
            await asyncio.sleep(0.05)
    following.cancel()
