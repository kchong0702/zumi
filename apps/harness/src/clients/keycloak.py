import httpx
from pydantic import BaseModel, ConfigDict, SecretStr

from src.core.config import AuthSettings


class _ExchangedToken(BaseModel):
    model_config = ConfigDict(
        extra="ignore", frozen=True, use_attribute_docstrings=True
    )

    access_token: str
    """The token for the audience asked for"""


async def exchange_token(
    auth: AuthSettings,
    client_secret: SecretStr,
    subject_token: str,
    audience: str,
    timeout_s: float,
) -> str:
    """The caller's subject_token exchanged, as the harness's client, for an access
    token for audience, through Keycloak's standard token exchange"""
    async with httpx.AsyncClient(timeout=timeout_s) as client:
        response = await client.post(
            auth.token_url,
            auth=(auth.client_id, client_secret.get_secret_value()),
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:token-exchange",
                "subject_token": subject_token,
                "subject_token_type": "urn:ietf:params:oauth:token-type:access_token",
                "requested_token_type": "urn:ietf:params:oauth:token-type:access_token",
                "audience": audience,
            },
        )
    response.raise_for_status()
    return _ExchangedToken.model_validate_json(response.content).access_token
