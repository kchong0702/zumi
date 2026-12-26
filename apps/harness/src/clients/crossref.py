import asyncio
from collections.abc import Collection
from urllib.parse import quote

import httpx
from pydantic import BaseModel, ConfigDict, Field

from src.core.config import CrossrefSettings


class _Update(BaseModel):
    model_config = ConfigDict(
        extra="ignore", frozen=True, use_attribute_docstrings=True
    )

    type: str
    """What the update is, such as retraction or correction"""


class _Work(BaseModel):
    model_config = ConfigDict(
        extra="ignore", frozen=True, use_attribute_docstrings=True
    )

    updated_by: tuple[_Update, ...] = Field(default=(), alias="updated-by")
    """The notices that update the work, Retraction Watch's included"""


class _Found(BaseModel):
    model_config = ConfigDict(
        extra="ignore", frozen=True, use_attribute_docstrings=True
    )

    message: _Work
    """The work"""


def crossref_client(settings: CrossrefSettings, user_agent: str) -> httpx.AsyncClient:
    """A client of Crossref's REST API, which needs no key, ignoring the proxy and
    certificate settings of the environment"""
    return httpx.AsyncClient(
        base_url=str(settings.url),
        timeout=settings.timeout_s,
        limits=httpx.Limits(max_connections=settings.max_connections),
        headers={"User-Agent": user_agent},
        trust_env=False,
    )


async def crossref_retracted(
    client: httpx.AsyncClient,
    retraction_types: Collection[str],
    timeout_s: float,
    doi: str,
) -> bool | None:
    """Whether Crossref records an update of one of retraction_types to doi, none when
    it holds no record of doi; raises httpx.HTTPError or pydantic's ValidationError
    when it can't tell, and TimeoutError when it takes more than timeout_s seconds"""
    async with asyncio.timeout(timeout_s):
        response = await client.get(f"works/{quote(doi, safe='')}")
    if response.status_code == httpx.codes.NOT_FOUND:
        return None
    response.raise_for_status()
    return any(
        update.type in retraction_types
        for update in _Found.model_validate_json(response.content).message.updated_by
    )
