import asyncio
from collections.abc import Callable, Sequence
from functools import partial, update_wrapper
from pathlib import Path, PurePosixPath

import structlog
from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, ToolMessage
from langchain_core.tools import BaseTool, StructuredTool, ToolException
from langgraph.errors import GraphBubbleUp
from pydantic import ConfigDict, Field, create_model

from src.agents.prompt import read_prompt
from src.agents.sothoth.drawer import DrawerState
from src.agents.sothoth.tools.ask_about_spec import ask_about_spec_tool
from src.agents.sothoth.tools.render_diagram import render_diagram_tool
from src.core.config import DiagramSettings
from src.infrastructure.diagrams import DiagramSpec, diagram_failures
from src.infrastructure.diagrams.fallbacks import (
    dot_source,
    drawio_from_layout,
    mermaid_block,
)
from src.infrastructure.diagrams.render import graphviz_layout, render_drawio
from src.infrastructure.sources import Sandbox, claims


def _wiki_file(path: str) -> PurePosixPath:
    """path's place in the wiki, from its root; raises ToolException for a path outside
    it, in a hidden folder or sources/, or not ending in .drawio.svg"""
    parts = PurePosixPath(path).parts
    if (
        parts[:2] != ("/", "wiki")
        or len(parts) < 3
        or not path.endswith(".drawio.svg")
        or any(part.startswith(".") for part in parts[2:])
        or parts[2].casefold() == "sources"
    ):
        raise ToolException(
            "path must be a .drawio.svg file in /wiki/, outside sources/ and hidden"
            " folders, such as /wiki/k8s/ingress.drawio.svg"
        )
    return PurePosixPath(*parts[2:])


def _changed_sentences(
    wiki: Path, file: PurePosixPath, old: DiagramSpec, new: DiagramSpec
) -> list[str]:
    """The sentences of the pages embedding file that cite the lines of an item the
    spec added, removed or changed"""
    before = {item.id: item for item in (*old.boxes, *old.arrows)}
    after = {item.id: item for item in (*new.boxes, *new.arrows)}
    cited = {
        (citation.source_id, citation.first, citation.last)
        for id in before.keys() | after.keys()
        if before.get(id) != after.get(id)
        for item in (before.get(id), after.get(id))
        if item is not None
        for claim in claims(item.cites)
        for citation in claim.citations
    }
    found = []
    for page in sorted(wiki.rglob("*.md")):
        name = page.relative_to(wiki)
        if any(part.startswith(".") for part in name.parts):
            continue
        text = page.read_text(errors="replace")
        if f"[[{file}" not in text:
            continue
        found.extend(
            f"/wiki/{name.as_posix()}: {claim.text}"
            for claim in claims(text)
            if any(
                (citation.source_id, citation.first, citation.last) in cited
                for citation in claim.citations
            )
        )
    return found


async def _graphviz_drawing(
    sandbox: Sandbox, spec: DiagramSpec, settings: DiagramSettings
) -> str | None:
    """spec laid out by Graphviz and drawn by draw.io, when it has no box inside
    another and the drawing passes every check"""
    if any(box.inside is not None for box in spec.boxes):
        return None
    layout = await graphviz_layout(sandbox, dot_source(spec), settings)
    rendered = await render_drawio(sandbox, drawio_from_layout(spec, layout), settings)
    return None if diagram_failures(spec, rendered) else rendered.svg


async def _draw(
    model: Callable[[], BaseChatModel],
    middleware: Sequence[AgentMiddleware],
    recursion_limit: int | None,
    sandbox: Sandbox,
    wiki: Path,
    settings: DiagramSettings,
    specs: dict[PurePosixPath, DiagramSpec],
    asked: dict[PurePosixPath, int],
    path: str,
    spec: DiagramSpec,
) -> str:
    """Has the drawer draw spec at path, or ask about it first, after deleting the
    drawing of the path's earlier spec; falls back to Graphviz, then to a Mermaid
    block"""
    file = _wiki_file(path)
    target = wiki / file
    if target.exists() and file not in specs:
        raise ToolException(f"{path} already exists. Draw to a new file.")
    await asyncio.to_thread(target.unlink, missing_ok=True)
    changed = (
        []
        if file not in specs
        else await asyncio.to_thread(_changed_sentences, wiki, file, specs[file], spec)
    )
    specs[file] = spec
    rewrite = (
        "\n\nThese sentences cite items the spec changed. Rewrite only them, to match"
        " the new spec:\n" + "\n".join(f"- {sentence}" for sentence in changed)
        if changed
        else ""
    )
    log = structlog.stdlib.get_logger().bind(path=path)
    graph = create_agent(
        model(),
        tools=[
            render_diagram_tool(
                spec,
                partial(render_drawio, sandbox, settings=settings),
                settings.max_renders,
            ),
            *(
                [ask_about_spec_tool()]
                if asked.get(file, 0) < settings.max_questions
                else []
            ),
        ],
        system_prompt=read_prompt(Path(__file__).parents[1] / "drawer.md"),
        middleware=middleware,
        state_schema=DrawerState,
        name="drawer",
    ).with_config(recursion_limit=recursion_limit)
    try:
        state = await graph.ainvoke(
            {"messages": [HumanMessage(spec.model_dump_json(indent=1))]}
        )
    except GraphBubbleUp:
        raise
    except Exception:
        log.warning("the drawer failed", exc_info=True)
        state = {"messages": []}
    last = state["messages"][-1] if state["messages"] else None
    if isinstance(last, ToolMessage) and last.name == "ask_about_spec":
        asked[file] = asked.get(file, 0) + 1
        return (
            f"The drawer asks before drawing {path}. {last.text} Answer by changing the"
            " spec and calling draw_diagram again with the whole spec." + rewrite
        )
    drawing = state.get("drawing")
    note = "" if last is None or isinstance(last, ToolMessage) else last.text.strip()
    if drawing is None:
        try:
            drawing = await _graphviz_drawing(sandbox, spec, settings)
        except GraphBubbleUp:
            raise
        except Exception:
            log.warning("the Graphviz fallback failed", exc_info=True)
        note = "No drawing of the drawer's passed the checks, so Graphviz laid it out."
    if drawing is None:
        return (
            f"No drawing passed the checks, so {path} was not saved. Put this Mermaid"
            " diagram in the note instead, and no embed of it:\n\n"
            + mermaid_block(spec)
            + rewrite
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    await asyncio.to_thread(target.write_text, drawing)
    return (
        f"Drew {path}. Embed it in the note where it belongs as ![[{file}]]."
        + (f"\n\n{note}" if note else "")
        + rewrite
    )


async def _draw_diagram(
    model: Callable[[], BaseChatModel],
    middleware: Sequence[AgentMiddleware],
    recursion_limit: int | None,
    sandbox: Sandbox,
    wiki: Path,
    settings: DiagramSettings,
    specs: dict[PurePosixPath, DiagramSpec],
    asked: dict[PurePosixPath, int],
    path: str,
    spec: DiagramSpec,
) -> str:
    """Has the drawer draw spec as an editable draw.io diagram saved at path, or ask
    about the spec first; falls back to Graphviz, then to a Mermaid block"""
    try:
        return await _draw(
            model,
            middleware,
            recursion_limit,
            sandbox,
            wiki,
            settings,
            specs,
            asked,
            path,
            spec,
        )
    except (GraphBubbleUp, ToolException):
        raise
    except Exception:
        structlog.stdlib.get_logger().warning("the diagram failed", exc_info=True)
        return "The diagram failed. Write the note without it, and no embed of it."


def draw_diagram_tool(
    model: Callable[[], BaseChatModel],
    middleware: Sequence[AgentMiddleware],
    recursion_limit: int | None,
    sandbox: Sandbox,
    wiki: Path,
    settings: DiagramSettings,
) -> BaseTool:
    """draw_diagram, which has the drawer, on a new chat model from model whose calls go
    through middleware, draw a spec in sandbox and save it in the wiki checkout at
    wiki"""
    return StructuredTool.from_function(
        coroutine=update_wrapper(
            partial(
                _draw_diagram,
                model,
                middleware,
                recursion_limit,
                sandbox,
                wiki,
                settings,
                {},
                {},
            ),
            _draw_diagram,
        ),
        name="draw_diagram",
        args_schema=create_model(
            "DrawDiagramArgs",
            __config__=ConfigDict(extra="forbid"),
            path=(
                str,
                Field(
                    description="Where to save it, a new .drawio.svg file in /wiki/,"
                    " such as /wiki/k8s/ingress.drawio.svg"
                ),
            ),
            spec=(
                DiagramSpec,
                Field(description="Every box and arrow the diagram shows"),
            ),
        ),
        handle_tool_error=True,
        handle_validation_error=True,
    )
