import asyncio
from functools import partial, update_wrapper

from langchain_core.tools import BaseTool, StructuredTool
from pydantic import ConfigDict, Field, create_model
from z0_guardrail import AGENT_TRUST, Origin

from src.infrastructure.wiki import Checkout, search


async def _search_wiki(checkout: Checkout, limit: int, query: str) -> str:
    """Finds the wiki pages that hold every word of query, best first, each with the
    part that matched, the pages it links to and the pages that link to it, inside
    <search_wiki untrusted>"""
    hits = await asyncio.to_thread(search, checkout.index, checkout.path, query, limit)
    if not hits:
        return "No page holds every word."
    return AGENT_TRUST.wrap_untrusted(
        "search_wiki",
        "\n\n".join(
            f"/wiki/{hit.path}\n{hit.snippet.strip()}\n"
            f"Links to: {', '.join(f'[[{link}]]' for link in hit.links) or 'none'}\n"
            f"Linked from: {', '.join(f'/wiki/{page}' for page in hit.linked_from) or 'none'}"
            for hit in hits
        ),
        Origin.OUTSIDE,
    )


def search_wiki_tool(checkout: Checkout, limit: int) -> BaseTool:
    """search_wiki, which searches the run's checkout of the user's wiki for at most
    limit pages"""
    return StructuredTool.from_function(
        coroutine=update_wrapper(partial(_search_wiki, checkout, limit), _search_wiki),
        name="search_wiki",
        args_schema=create_model(
            "SearchWikiArgs",
            __config__=ConfigDict(extra="forbid"),
            query=(
                str,
                Field(description="The words a page must hold, separated by spaces"),
            ),
        ),
    )
