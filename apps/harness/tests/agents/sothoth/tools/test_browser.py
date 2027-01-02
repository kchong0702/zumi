import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from src.agents import build_agent, load_agents
from src.agents.sothoth.middlewares.browser_page_middleware import BrowserPageMiddleware
from src.agents.sothoth.tools import BROWSER_TOOLS, open_browser
from src.core.config import BrowserCommand, get_settings
from tests.conftest import ScriptedChatModel, unbilled


async def test_sothoth_browses_a_page_and_answers_from_it(site: str):
    agent = load_agents(get_settings().agents, get_settings().models)["sothoth"]
    model = ScriptedChatModel(
        replies=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "browser_navigate",
                        "args": {"url": f"{site}/index.html"},
                        "id": "call-1",
                    }
                ],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "browser_snapshot",
                        "args": {"filename": "outline.yml"},
                        "id": "call-2",
                    }
                ],
            ),
            AIMessage(f"The notes are titled Field notes ({site}/index.html)."),
        ]
    )

    async with open_browser(BrowserCommand(), uuid4(), unbilled) as tools:
        result = await build_agent(
            agent,
            model=model,
            recursion_limit=25,
            tools=tools,
            middleware=[BrowserPageMiddleware(1)],
        ).ainvoke({"messages": [HumanMessage("What are the field notes called?")]})

    opened, snapshot = [m for m in result["messages"] if isinstance(m, ToolMessage)]
    assert opened.text.startswith("<page untrusted>")
    assert "Page Title: Field notes" in opened.text
    assert snapshot.text.startswith("<page untrusted>")
    assert snapshot.text.lower().count("</page>") == 1
    assert 'link "The paper"' in snapshot.text
    assert {
        name for name in model.offered_tools[0] if name.startswith("browser_")
    } == BROWSER_TOOLS
    assert all((tool.metadata or {})["codename"] == "Traversal" for tool in tools)
    assert result["messages"][-1].text.endswith(f"({site}/index.html).")


class _RedirectToPath(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/local":
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<title>Local page</title>")
            return
        self.send_response(302)
        self.send_header("Location", self.path.removeprefix("/"))
        self.end_headers()


async def test_the_browser_never_opens_google_or_bing():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _RedirectToPath)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    redirect = f"http://127.0.0.1:{server.server_port}"
    try:
        async with open_browser(
            get_settings().browser_connection, uuid4(), unbilled
        ) as tools:
            navigate = next(tool for tool in tools if tool.name == "browser_navigate")
            local = str(await navigate.ainvoke({"url": f"{redirect}/local"}))
            assert "Page Title: Local page" in local, local
            for url in [
                "https://www.google.com/search?q=sessions",
                "http://google.com/search?q=sessions",
                "https://google.com/",
                "https://www.bing.com/search?q=sessions",
                "http://bing.com/search?q=sessions",
                "https://www.google.co.uk/search?q=sessions",
                "https://maps.google.co.jp/",
                "https://news.google.com/",
                "https://cn.bing.com/search?q=sessions",
            ]:
                for opened_url in [url, f"{redirect}/{url}"]:
                    opened = str(await navigate.ainvoke({"url": opened_url}))

                    assert (
                        "net::ERR_" in opened or "Page URL: chrome-error://" in opened
                    ), f"{opened_url}: {opened}"
    finally:
        server.shutdown()


class _LocalPage(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"<title>Local page</title>")


async def test_a_navigation_right_after_a_failed_one_loads_the_page():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _LocalPage)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))
        closed_port = closed.getsockname()[1]
    urls = [f"http://127.0.0.1:{port}/" for port in (closed_port, server.server_port)]
    model = ScriptedChatModel(
        replies=[
            *(
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "browser_navigate",
                            "args": {"url": url},
                            "id": f"call-{attempt}-{url}",
                        }
                    ],
                )
                for attempt in range(5)
                for url in urls
            ),
            AIMessage("Done."),
        ]
    )
    try:
        async with open_browser(BrowserCommand(), uuid4(), unbilled) as tools:
            result = await create_agent(
                model, tools, middleware=[BrowserPageMiddleware(1)]
            ).ainvoke({"messages": [HumanMessage("Open the pages.")]})
    finally:
        server.shutdown()

    opened = [m.text for m in result["messages"] if isinstance(m, ToolMessage)]
    for failed, loaded in zip(opened[::2], opened[1::2], strict=True):
        assert "net::ERR_CONNECTION_REFUSED" in failed, failed
        assert "### Error" not in loaded, loaded
        assert "Ran Playwright code" in loaded, loaded
