import asyncio
import json
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx
import uvicorn
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import Receive, Scope, Send


@dataclass
class TokenMeter:
    upstream: str
    timeout_s: float
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0

    def count(self, body: bytes) -> None:
        """Adds the usage an OpenAI-compatible answer reports, whether one JSON body or
        server-sent events"""
        text = body.decode(errors="replace")
        events = [
            line.removeprefix("data:").strip()
            for line in text.splitlines()
            if line.startswith("data:")
        ]
        for event in events or [text]:
            try:
                usage = json.loads(event).get("usage") or {}
            except (json.JSONDecodeError, AttributeError):
                continue
            self.input_tokens += usage.get(
                "prompt_tokens", usage.get("input_tokens", 0)
            )
            self.output_tokens += usage.get(
                "completion_tokens", usage.get("output_tokens", 0)
            )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Forwards a store's model call to the upstream gateway and counts its usage"""
        request = Request(scope, receive)
        async with httpx.AsyncClient(timeout=self.timeout_s) as client:
            answer = await client.request(
                request.method,
                self.upstream.rstrip("/") + request.url.path,
                params=request.query_params,
                headers={
                    name: value
                    for name, value in request.headers.items()
                    if name in ("authorization", "content-type", "accept")
                },
                content=await request.body(),
            )
        self.calls += 1
        self.count(answer.content)
        await Response(
            answer.content,
            answer.status_code,
            media_type=answer.headers.get("content-type"),
        )(scope, receive, send)

    @asynccontextmanager
    async def serve(self, port: int) -> AsyncIterator[None]:
        """Serves the meter on 127.0.0.1:port, already listening when the block starts,
        until it ends"""
        server = uvicorn.Server(
            uvicorn.Config(self, lifespan="off", log_level="warning")
        )
        serving = asyncio.create_task(
            server.serve([socket.create_server(("127.0.0.1", port))])
        )
        try:
            yield
        finally:
            server.should_exit = True
            await serving
