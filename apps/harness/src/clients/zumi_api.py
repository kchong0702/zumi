import asyncio
import hashlib
import time
from collections.abc import AsyncGenerator
from contextlib import suppress
from contextvars import ContextVar
from typing import Literal, override
from uuid import UUID

import httpx2
import structlog
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from src.clients.errors import (
    RunTokenRefused,
    RunTokenUnavailable,
    UploadUnreadable,
    WikiAccessUnavailable,
)
from src.clients.keycloak import IssuedToken, client_token, exchange_token
from src.core.config import AuthSettings, McpSettings, ZumiApiSettings
from src.infrastructure.observability.propagation import traced_client

_REFUSALS = {
    "agent_access_ended": "Agents may no longer act for this user",
    "run_ended": "This run may no longer act for the user",
}
"""What an agent is told for each reason the Zumi API refuses a run token"""


class _Refusal(BaseModel):
    model_config = ConfigDict(
        extra="ignore", frozen=True, use_attribute_docstrings=True
    )

    code: Literal["agent_access_ended", "run_ended"]
    """Why the Zumi API refuses the run a run token"""


class RunToken(BaseModel):
    model_config = ConfigDict(
        extra="ignore", frozen=True, use_attribute_docstrings=True
    )

    access_token: str = Field(alias="accessToken")
    """The token the MCP server takes for the run, which speaks for the run's user"""

    expires_in: float = Field(alias="expiresIn")
    """Seconds until the token expires"""

    scope: str
    """The scopes the token grants, separated by spaces, such as openid search"""


class WikiAccess(BaseModel):
    model_config = ConfigDict(
        extra="ignore", frozen=True, use_attribute_docstrings=True
    )

    repo_url: str = Field(alias="repoUrl")
    """The HTTP URL of the user's wiki repo, which the Zumi API creates on first use"""

    access_token: str = Field(alias="accessToken")
    """The token git sends as its HTTP username, which reaches only that repo"""

    expires_in: float = Field(alias="expiresIn")
    """Seconds until the token expires"""


class StoredSource(BaseModel):
    model_config = ConfigDict(
        extra="ignore", frozen=True, use_attribute_docstrings=True
    )

    url: str
    """The Zumi API's link to the raw file, which only its owner can open"""


class ZumiApi:
    def __init__(
        self,
        api_url: str,
        mcp: McpSettings,
        settings: ZumiApiSettings,
        auth: AuthSettings,
        client_secret: SecretStr,
    ) -> None:
        """Calls the Zumi API at api_url to register runs, fetch their run tokens and
        end them"""
        self._api_url = api_url
        """The Zumi API's base URL"""

        self._mcp = mcp
        """The audience to register runs as and the timeout"""

        self._settings = settings
        """How often to try registering a run"""

        self.renew_before_s = mcp.renew_before_s
        """How long before a token expires that it is fetched again"""

        self._auth = auth
        """Where the harness gets tokens and its own client"""

        self._client_secret = client_secret
        """The harness's client secret"""

        self._harness_token: IssuedToken | None = None
        """The harness's own access token, once fetched"""

        self._harness_token_renew_at = 0.0
        """When, on the monotonic clock, to fetch the harness's own token again"""

    def _run_url(self, run_id: UUID) -> str:
        """The Zumi API's URL of the run"""
        return f"{self._api_url}/api/runs/{run_id}"

    async def _harness_bearer(self) -> dict[str, str]:
        """An Authorization header with the harness's own token, fetched again near its
        expiry"""
        if (
            self._harness_token is None
            or time.monotonic() >= self._harness_token_renew_at
        ):
            fetched_at = time.monotonic()
            self._harness_token = await client_token(
                self._auth, self._client_secret, self._mcp.timeout_s
            )
            self._harness_token_renew_at = (
                fetched_at + self._harness_token.expires_in - self.renew_before_s
            )
        return {"Authorization": f"Bearer {self._harness_token.access_token}"}

    async def register_run(self, run_id: UUID, access_token: str) -> bool:
        """Registers the run as the caller with access_token, trying again after a
        network error or a 5xx answer up to register_attempts times; logs each failure
        and returns whether it registered"""
        for attempt in range(self._settings.register_attempts):
            if attempt:
                await asyncio.sleep(self._settings.register_backoff_s)
            try:
                token = await exchange_token(
                    self._auth,
                    self._client_secret,
                    access_token,
                    self._mcp.audience,
                    self._mcp.timeout_s,
                )
                async with traced_client(timeout=self._mcp.timeout_s) as client:
                    response = await client.put(
                        self._run_url(run_id),
                        headers={"Authorization": f"Bearer {token}"},
                    )
                response.raise_for_status()
            except (httpx2.HTTPError, ValidationError) as error:
                structlog.stdlib.get_logger().warning(
                    "registering the run failed",
                    run_id=str(run_id),
                    attempt=attempt + 1,
                    exc_info=True,
                )
                if not (
                    isinstance(error, httpx2.TransportError)
                    or isinstance(error, httpx2.HTTPStatusError)
                    and error.response.is_server_error
                ):
                    return False
            else:
                return True
        return False

    async def run_token(self, run_id: UUID, user_id: UUID) -> RunToken:
        """A new run token for user_id's run; raises RunTokenRefused when the Zumi API
        won't give it one again, and RunTokenUnavailable when it gives none otherwise"""
        try:
            async with traced_client(timeout=self._mcp.timeout_s) as client:
                response = await client.post(
                    f"{self._api_url}/api/run-tokens",
                    headers=await self._harness_bearer(),
                    json={"runId": str(run_id), "userId": str(user_id)},
                )
            if response.is_error:
                with suppress(ValidationError):
                    raise RunTokenRefused(
                        _REFUSALS[_Refusal.model_validate_json(response.content).code]
                    )
            response.raise_for_status()
            return RunToken.model_validate_json(response.content)
        except (httpx2.HTTPError, ValidationError) as error:
            raise RunTokenUnavailable(
                "This run's token could not be fetched"
            ) from error

    async def wiki_access(self, run_id: UUID, user_id: UUID) -> WikiAccess:
        """A new token for the wiki repo of user_id's run; raises WikiAccessUnavailable
        when the Zumi API gives none"""
        try:
            async with traced_client(timeout=self._mcp.timeout_s) as client:
                response = await client.post(
                    f"{self._api_url}/api/wiki-tokens",
                    headers=await self._harness_bearer(),
                    json={"runId": str(run_id), "userId": str(user_id)},
                )
            response.raise_for_status()
            return WikiAccess.model_validate_json(response.content)
        except (httpx2.HTTPError, ValidationError) as error:
            raise WikiAccessUnavailable(
                "This run's wiki token could not be fetched"
            ) from error

    async def store_source(
        self,
        run_id: UUID,
        user_id: UUID,
        sha256: str,
        media_type: str,
        content: bytes,
        from_user: bool,
    ) -> str | None:
        """Keeps a raw source file for user_id's run by its SHA-256 and returns its
        link; logs a failure and returns None"""
        try:
            async with traced_client(timeout=self._mcp.timeout_s) as client:
                response = await client.put(
                    f"{self._api_url}/api/sources/{sha256}",
                    headers={
                        **await self._harness_bearer(),
                        "Run-Id": str(run_id),
                        "User-Id": str(user_id),
                        "Source-Origin": "user" if from_user else "web",
                        "Content-Type": media_type or "application/octet-stream",
                    },
                    content=content,
                )
            response.raise_for_status()
            return StoredSource.model_validate_json(response.content).url
        except (httpx2.HTTPError, ValidationError):
            structlog.stdlib.get_logger().warning(
                "the source's raw file was not kept",
                run_id=str(run_id),
                exc_info=True,
            )
            return None

    async def read_upload(
        self, run_tokens: httpx2.Auth, sha256: str, max_bytes: int
    ) -> tuple[str, bytes]:
        """The media type and bytes of the file with sha256 that the run's user
        uploaded, fetched with the run's token; raises UploadUnreadable when the Zumi
        API won't hand it over, it is bigger than max_bytes or doesn't match sha256"""
        asset = f"asset:{sha256}"
        content = bytearray()
        try:
            async with (
                traced_client(auth=run_tokens, timeout=self._mcp.timeout_s) as client,
                client.stream(
                    "GET", f"{self._api_url}/api/uploads/{sha256}"
                ) as response,
            ):
                if response.status_code in (
                    httpx2.codes.FORBIDDEN,
                    httpx2.codes.NOT_FOUND,
                ):
                    raise UploadUnreadable(
                        f"{asset} isn't a file this user uploaded, or it was deleted"
                    )
                response.raise_for_status()
                async for chunk in response.aiter_bytes():
                    content += chunk
                    if len(content) > max_bytes:
                        raise UploadUnreadable(
                            f"{asset} is bigger than {max_bytes} bytes, the most an "
                            "uploaded file may be"
                        )
                media_type = (
                    response.headers.get("content-type", "")
                    .split(";")[0]
                    .strip()
                    .lower()
                )
        except (RunTokenRefused, RunTokenUnavailable) as error:
            raise UploadUnreadable(f"{asset} could not be fetched: {error}") from error
        except httpx2.HTTPError as error:
            raise UploadUnreadable(
                f"The Zumi API could not hand over {asset}"
            ) from error
        if hashlib.sha256(content).hexdigest() != sha256:
            raise UploadUnreadable(
                f"The file the Zumi API handed over doesn't match {asset}"
            )
        return media_type, bytes(content)

    async def end_run(self, run_id: UUID) -> None:
        """Ends the run, logging a failure"""
        try:
            async with traced_client(timeout=self._mcp.timeout_s) as client:
                response = await client.delete(
                    self._run_url(run_id), headers=await self._harness_bearer()
                )
            response.raise_for_status()
        except (httpx2.HTTPError, ValidationError):
            structlog.stdlib.get_logger().warning(
                "ending the run at the Zumi API failed",
                run_id=str(run_id),
                exc_info=True,
            )

    def run_tokens(
        self, run_id: UUID, user_id: UUID, registered: bool
    ) -> "RunTokenAuth":
        """The tokens user_id's run acts with; an unregistered run gets none"""
        return RunTokenAuth(self, run_id, user_id, registered)


TOOL_CALL_ID: ContextVar[str | None] = ContextVar("tool_call_id", default=None)
"""The tool call an MCP request is made for, which the MCP server stores its result by"""


class RunTokenAuth(httpx2.Auth):
    def __init__(
        self, api: ZumiApi, run_id: UUID, user_id: UUID, registered: bool
    ) -> None:
        """Sends the MCP server the run's id and token for user_id from api and hands
        out its wiki token, both renewed before they expire; an unregistered run gets
        neither"""
        self._api = api
        """Where run tokens come from"""

        self._run_id = run_id
        """The run the tokens are for"""

        self._user_id = user_id
        """The user the run belongs to"""

        self.registered = registered
        """Whether the run may ask for tokens: not a wake, a harness run or one whose
        registering failed"""

        self._renewing = asyncio.Lock()
        """Held while the run's token is fetched, so calls at once share one token"""

        self._token: RunToken | None = None
        """The run's latest token, once fetched"""

        self._renew_at = 0.0
        """When, on the monotonic clock, to fetch the run's token again"""

        self._wiki: WikiAccess | None = None
        """The run's latest token for its user's wiki, once fetched"""

        self._wiki_renew_at = 0.0
        """When, on the monotonic clock, to fetch the run's wiki token again"""

    async def _current(self, renew: bool) -> RunToken:
        """The run's token, fetched again when renew is set or it nears expiry; raises
        RunTokenRefused for a run that isn't registered"""
        if not self.registered:
            raise RunTokenRefused(
                "This run could not be registered to act for the user"
            )
        async with self._renewing:
            if renew or self._token is None or time.monotonic() >= self._renew_at:
                fetched_at = time.monotonic()
                self._token = await self._api.run_token(self._run_id, self._user_id)
                self._renew_at = (
                    fetched_at + self._token.expires_in - self._api.renew_before_s
                )
            return self._token

    async def wiki_access(self) -> WikiAccess:
        """The run's token for its user's wiki, fetched again near expiry; raises
        WikiAccessUnavailable for a run that isn't registered"""
        if not self.registered:
            raise WikiAccessUnavailable(
                "This run could not be registered to act for the user"
            )
        if self._wiki is None or time.monotonic() >= self._wiki_renew_at:
            fetched_at = time.monotonic()
            self._wiki = await self._api.wiki_access(self._run_id, self._user_id)
            self._wiki_renew_at = (
                fetched_at + self._wiki.expires_in - self._api.renew_before_s
            )
        return self._wiki

    async def store_source(
        self, sha256: str, media_type: str, content: bytes, from_user: bool
    ) -> str | None:
        """Keeps a raw source file of the run by its SHA-256 and returns its link, none
        for a run that isn't registered or when it could not be kept"""
        if not self.registered:
            return None
        return await self._api.store_source(
            self._run_id, self._user_id, sha256, media_type, content, from_user
        )

    async def read_upload(self, sha256: str, max_bytes: int) -> tuple[str, bytes]:
        """The media type and bytes of the file with sha256 the run's user uploaded,
        at most max_bytes; raises UploadUnreadable when it can't be read"""
        return await self._api.read_upload(self, sha256, max_bytes)

    async def access_token(self) -> str:
        """The run's token, renewed near expiry; raises RunTokenRefused for a run that
        isn't registered"""
        return (await self._current(renew=False)).access_token

    async def scope(self) -> frozenset[str]:
        """The scopes the run's token grants"""
        return frozenset((await self._current(renew=False)).scope.split())

    @override
    async def async_auth_flow(
        self, request: httpx2.Request
    ) -> AsyncGenerator[httpx2.Request, httpx2.Response]:
        """Sends request with the run's id and token and the tool call's id, and once
        more with a new token when the MCP server answers 401"""
        request.headers["Run-Id"] = str(self._run_id)
        if (tool_call_id := TOOL_CALL_ID.get()) is not None:
            request.headers["Idempotency-Key"] = tool_call_id
        token = await self._current(renew=False)
        request.headers["Authorization"] = f"Bearer {token.access_token}"
        response = yield request
        if response.status_code == httpx2.codes.UNAUTHORIZED:
            token = await self._current(renew=True)
            request.headers["Authorization"] = f"Bearer {token.access_token}"
            yield request


def zumi_api_client(
    mcp: McpSettings,
    settings: ZumiApiSettings,
    auth: AuthSettings,
    client_secret: SecretStr | None,
) -> ZumiApi | None:
    """The Zumi API's client, or None when no MCP server is set"""
    if mcp.url is None or mcp.api_url is None or client_secret is None:
        return None
    return ZumiApi(mcp.api_url, mcp, settings, auth, client_secret)
