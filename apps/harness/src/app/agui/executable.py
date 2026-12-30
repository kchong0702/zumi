from collections.abc import Awaitable, Callable, Collection
from contextlib import AbstractAsyncContextManager
from uuid import UUID

from langgraph.graph.state import CompiledStateGraph
from pydantic import BaseModel, ConfigDict, Field

from src.agents.enums import Mode
from src.clients.zumi_api import RunTokenAuth
from src.features.threads.enums import ThreadKind


class Executable(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, use_attribute_docstrings=True
    )

    name: str = Field(pattern=r"^[a-z][a-z0-9-]*$")
    """The agent's name in its events, usage and traces, such as sothoth"""

    model_provider: str
    """The provider the agent's models run on, which its usage names, such as openai"""

    thread_kinds: frozenset[ThreadKind]
    """The kinds of thread the agent runs on; a thread's kind decides its agent"""

    shared_state: dict[str, str] = {}
    """The keys of the graph's state the client gets as AG-UI shared state, such as
    notes, each with the key that holds its value as last saved, such as saved_notes"""

    answer_name: str | None = None
    """The agent the research agent's answers are sent as in the agent's runs, such as
    research-agent, whose answer a run's forwardedProps.save may name; none when the
    agent saves no answers"""

    forced_tools: dict[Mode, str] = {}
    """The tool the agent's first model call of a run must call, by the message's mode,
    deep_research on a research thread; a mode not listed leaves the model free"""

    decision_refusal: Callable[[UUID], Awaitable[str | None]] | None = None
    """The reply to a user's decision at their daily limit, given the user, none under
    it; a decision that gets one, any but to discard, leaves what it is on waiting"""

    open_graph: Callable[
        [UUID, RunTokenAuth | None, UUID, Collection[str]],
        AbstractAsyncContextManager[CompiledStateGraph],
    ]
    """Opens the agent's graph for one run, given the run's id, its tokens, none without
    an MCP server, its user and what the user switched off"""
