import json
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import override

import pytest

from src.core.config import get_settings

Verdict = Callable[[str], bool]
"""Whether the stand-in judge says yes, given the prompt it was sent"""


@dataclass
class Gateway:
    url: str
    verdict: Verdict = lambda prompt: True
    requests: list[tuple[str, str | None, str, str]] = field(default_factory=list)
    """Each chat completion the gateway was sent: its path, Authorization header,
    model and every message's text, joined"""


class _GatewayHandler(BaseHTTPRequestHandler):
    gateway: Gateway

    def do_POST(self) -> None:
        """Answers a chat completion with the verdict as the judge's JSON"""
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        prompt = "\n".join(str(message["content"]) for message in body["messages"])
        self.gateway.requests.append(
            (self.path, self.headers.get("Authorization"), body["model"], prompt)
        )
        content = json.dumps(
            {
                "rationale": "The stand-in judged it.",
                "result": self.gateway.verdict(prompt),
            }
        )
        data = json.dumps(
            {
                "id": "completion",
                "object": "chat.completion",
                "created": 0,
                "model": body["model"],
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": content},
                    }
                ],
                "usage": {
                    "prompt_tokens": 1,
                    "completion_tokens": 1,
                    "total_tokens": 2,
                },
            }
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    @override
    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> Iterator[Gateway]:
    """A stand-in for the OpenAI-compatible endpoint the eval judges call, which
    EVALS_MODEL_BASE_URL, EVALS_MODEL_API_KEY and EVALS_MODEL_NAME point at"""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _GatewayHandler)
    found = Gateway(url=f"http://127.0.0.1:{server.server_port}/v1")
    _GatewayHandler.gateway = found
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("EVALS_MODEL_BASE_URL", found.url)
    monkeypatch.setenv("EVALS_MODEL_API_KEY", "evals-key")
    monkeypatch.setenv("EVALS_MODEL_NAME", "judge-model")
    monkeypatch.setenv("OPENAI_API_KEY", "")
    get_settings.cache_clear()
    yield found
    server.shutdown()


EVALS_CLIENT = "zumi-evals"
"""The realm client the eval commands sign in as"""


@pytest.fixture
def evals_client(monkeypatch: pytest.MonkeyPatch) -> str:
    """Has the harness take runs marked as evals from EVALS_CLIENT"""
    monkeypatch.setenv("EVALS_KEYCLOAK_CLIENT_ID", EVALS_CLIENT)
    get_settings.cache_clear()
    return EVALS_CLIENT
