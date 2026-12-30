from collections.abc import Mapping
from pathlib import Path

from deepagents.backends import StoreBackend
from deepagents.middleware.filesystem import FilesystemMiddleware
from deepagents.middleware.skills import SkillsMiddleware, SkillsState
from langchain.agents.middleware import AgentMiddleware, before_agent
from langgraph.runtime import Runtime
from langgraph.store.memory import InMemoryStore

from src.agents.prompt import read_prompt


@before_agent(state_schema=SkillsState)
def reload_skills(state: SkillsState, runtime: Runtime) -> dict[str, None]:
    """Forgets the skills an earlier run of the thread loaded"""
    return {"skills_metadata": None}


async def installed_skills(files: Mapping[str, str]) -> list[AgentMiddleware]:
    """The middleware that tells the agent of the skills in files, by path, and lets it
    read those files and nothing else; none without files"""
    if not files:
        return []
    backend = StoreBackend(store=InMemoryStore(), namespace=lambda _: ("skills",))
    await backend.aupload_files([(path, text.encode()) for path, text in files.items()])
    return [
        FilesystemMiddleware(
            backend=backend,
            tools=["read_file"],
            tool_token_limit_before_evict=None,
            human_message_token_limit_before_evict=None,
        ),
        reload_skills,
        SkillsMiddleware(
            backend=backend,
            sources=[("/", "Installed")],
            system_prompt=read_prompt(
                Path(__file__).parents[1] / "prompts/middlewares/installed_skills.md"
            ),
        ),
    ]
