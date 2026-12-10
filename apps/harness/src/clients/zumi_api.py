import time
from collections.abc import AsyncGenerator
from contextlib import suppress
from typing import Literal, override
from urllib.parse import quote
from uuid import UUID

import httpx
import structlog
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from src.clients.errors import RunTokenRefused, RunTokenUnavailable
from src.clients.keycloak import IssuedToken, client_token, exchange_token
from src.core.config import AuthSettings, McpHubSettings

_REFUSALS = {
    "agent_access_ended": "Agents may no longer act for this user",
    "run_ended": "This run may no longer act for the user",
}
"""What an agent is told for each reason the Zumi API refuses a run token"""

_UNREGISTERED = "This run could not be registered to act for the user"
"""What an agent is told when its run gets no run tokens because registering it failed"""

_UNAVAILABLE = "This run's token could not be fetched"
"""What an agent is told when the Zumi API gives no run token for another reason"""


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
    """The token the hub takes for the run, which speaks for the run's user"""

    expires_in: float = Field(alias="expiresIn")
    """Seconds until the token expires"""

    scope: str
    """The scopes the token grants, separated by spaces, such as openid search"""


class ZumiApi:
    def __init__(
        self,
        api_url: str,
        hub: McpHubSettings,
        auth: AuthSettings,
        client_secret: SecretStr,
    ) -> None:
        """Calls the Zumi API at api_url to register runs, fetch their run tokens and
        end them"""
        self._api_url = api_url
        """The Zumi API's base URL"""

        self._hub = hub
        """The audience to register runs as and the timeout"""

        self.renew_before_s = hub.renew_before_s
        """How long before a token expires that it is fetched again"""

        self._auth = auth
        """Where the harness gets tokens and its own client"""

        self._client_secret = client_secret
        """The harness's client secret"""

        self._harness_token: IssuedToken | None = None
        """The harness's own access token, once fetched"""

        self._harness_token_renew_at = 0.0
        """When, on the monotonic clock, to fetch the harness's own token again"""

    def _run_url(self, run_id: str) -> str:
        """The Zumi API's URL of the run"""
        return f"{self._api_url}/api/runs/{quote(run_id, safe='')}"

    async def _harness_bearer(self) -> dict[str, str]:
        """An Authorization header with the harness's own token, fetched again near its
        expiry"""
        if (
            self._harness_token is None
            or time.monotonic() >= self._harness_token_renew_at
        ):
            fetched_at = time.monotonic()
            self._harness_token = await client_token(
                self._auth, self._client_secret, self._hub.timeout_s
            )
            self._harness_token_renew_at = (
                fetched_at + self._harness_token.expires_in - self.renew_before_s
            )
        return {"Authorization": f"Bearer {self._harness_token.access_token}"}

    async def register_run(self, run_id: str, agent: str, access_token: str) -> bool:
        """Registers the run on agent as the caller with access_token; logs a failure and
        returns whether it registered"""
        try:
            token = await exchange_token(
                self._auth,
                self._client_secret,
                access_token,
                self._hub.audience,
                self._hub.timeout_s,
            )
            async with httpx.AsyncClient(timeout=self._hub.timeout_s) as client:
                response = await client.put(
                    self._run_url(run_id),
                    headers={"Authorization": f"Bearer {token}"},
                    json={"agent": agent},
                )
            response.raise_for_status()
        except (httpx.HTTPError, ValidationError):
            structlog.stdlib.get_logger().warning(
                "the run runs without the hub's tools: registering it failed",
                run_id=run_id,
                exc_info=True,
            )
            return False
        return True

    async def run_token(self, run_id: str, user_id: UUID) -> RunToken:
        """A new run token for user_id's run; raises RunTokenRefused when the Zumi API
        won't give it one again, and RunTokenUnavailable when it gives none otherwise"""
        try:
            async with httpx.AsyncClient(timeout=self._hub.timeout_s) as client:
                response = await client.post(
                    f"{self._api_url}/api/run-tokens",
                    headers=await self._harness_bearer(),
                    json={"runId": run_id, "userId": str(user_id)},
                )
            if response.is_error:
                with suppress(ValidationError):
                    raise RunTokenRefused(
                        _REFUSALS[_Refusal.model_validate_json(response.content).code]
                    )
            response.raise_for_status()
            return RunToken.model_validate_json(response.content)
        except (httpx.HTTPError, ValidationError) as error:
            raise RunTokenUnavailable(_UNAVAILABLE) from error

    async def end_run(self, run_id: str) -> None:
        """Ends the run, logging a failure"""
        try:
            async with httpx.AsyncClient(timeout=self._hub.timeout_s) as client:
                response = await client.delete(
                    self._run_url(run_id), headers=await self._harness_bearer()
                )
            response.raise_for_status()
        except (httpx.HTTPError, ValidationError):
            structlog.stdlib.get_logger().warning(
                "ending the run at the Zumi API failed", run_id=run_id, exc_info=True
            )


class RunTokenAuth(httpx.Auth):
    def __init__(
        self, api: ZumiApi, run_id: str, user_id: UUID, registered: bool
    ) -> None:
        """Sends the hub the run's id and its run token for user_id from api, renewed
        before it expires; a run that isn't registered gets none"""
        self._api = api
        """Where run tokens come from"""

        self._run_id = run_id
        """The run the tokens are for"""

        self._user_id = user_id
        """The user the run belongs to"""

        self._registered = registered
        """Whether the run may ask for tokens, false once registering it failed"""

        self._token: RunToken | None = None
        """The run's latest token, once fetched"""

        self._renew_at = 0.0
        """When, on the monotonic clock, to fetch the run's token again"""

    async def _current(self, renew: bool) -> RunToken:
        """The run's token, fetched again when renew is set or it nears expiry; raises
        RunTokenRefused for a run that isn't registered"""
        if not self._registered:
            raise RunTokenRefused(_UNREGISTERED)
        if renew or self._token is None or time.monotonic() >= self._renew_at:
            fetched_at = time.monotonic()
            self._token = await self._api.run_token(self._run_id, self._user_id)
            self._renew_at = (
                fetched_at + self._token.expires_in - self._api.renew_before_s
            )
        return self._token

    async def scope(self) -> frozenset[str]:
        """The scopes the run's token grants"""
        return frozenset((await self._current(renew=False)).scope.split())

    @override
    async def async_auth_flow(
        self, request: httpx.Request
    ) -> AsyncGenerator[httpx.Request, httpx.Response]:
        """Sends request with the run's id and token, and once more with a new token
        when the hub answers 401"""
        request.headers["Run-Id"] = self._run_id
        token = await self._current(renew=False)
        request.headers["Authorization"] = f"Bearer {token.access_token}"
        response = yield request
        if response.status_code == httpx.codes.UNAUTHORIZED:
            token = await self._current(renew=True)
            request.headers["Authorization"] = f"Bearer {token.access_token}"
            yield request


def zumi_api_client(
    hub: McpHubSettings, auth: AuthSettings, client_secret: SecretStr | None
) -> ZumiApi | None:
    """The Zumi API's client, or None when no MCP hub is set"""
    if hub.url is None or hub.api_url is None or client_secret is None:
        return None
    return ZumiApi(hub.api_url, hub, auth, client_secret)
