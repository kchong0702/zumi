import asyncio
import socket
from collections.abc import Iterable
from ipaddress import IPv4Address, IPv6Address, ip_address, ip_network
from typing import override

import anyio
import httpcore
import httpx

from src.core.config import SourcesSettings
from src.infrastructure.sources.errors import SourceUnreadable
from src.infrastructure.sources.schemas import Downloaded

_EMBEDDED_IPV4 = (ip_network("64:ff9b::/96"), ip_network("::/96"))
"""The well-known NAT64 prefix and the IPv4-compatible one, whose addresses reach the
IPv4 address they end with"""


def _public(address: IPv4Address | IPv6Address) -> bool:
    """Whether address is public, a NAT64 or IPv4-compatible address by the IPv4
    address it reaches"""
    if any(address in prefix for prefix in _EMBEDDED_IPV4):
        return IPv4Address(int(address) & 0xFFFFFFFF).is_global
    return address.is_global


class _PublicNetwork(httpcore.AsyncNetworkBackend):
    def __init__(self) -> None:
        """Connects only to public addresses"""
        self._backend = httpcore.AnyIOBackend()
        """The network backend that connects"""

    @override
    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        """Connects to the first address host resolves to that answers, refusing a
        host any of whose addresses isn't public"""
        try:
            resolved = await anyio.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as error:
            raise httpcore.ConnectError(f"{host} could not be resolved") from error
        addresses = [ip_address(info[4][0]) for info in resolved]
        if not addresses or not all(_public(address) for address in addresses):
            raise httpcore.ConnectError(f"{host} is not a public address")
        for address in addresses[:-1]:
            try:
                return await self._backend.connect_tcp(
                    str(address), port, timeout, local_address, socket_options
                )
            except httpcore.ConnectError:
                continue
        return await self._backend.connect_tcp(
            str(addresses[-1]), port, timeout, local_address, socket_options
        )

    @override
    async def sleep(self, seconds: float) -> None:
        """Waits seconds"""
        await self._backend.sleep(seconds)


class PublicTransport(httpx.AsyncHTTPTransport):
    def __init__(self) -> None:
        """An HTTP transport that reaches only public addresses, checked on every
        connection it opens, redirects included"""
        super().__init__(trust_env=False)
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=httpx.create_ssl_context(trust_env=False),
            network_backend=_PublicNetwork(),
        )


async def download(
    url: str,
    settings: SourcesSettings,
    transport: httpx.AsyncBaseTransport,
    etag: str | None = None,
    last_modified: str | None = None,
) -> Downloaded:
    """The file at url without its fragment, after redirects, asked for only when it
    no longer matches etag or last_modified when given; raises SourceUnreadable when
    url isn't a valid address, can't be fetched, answers an HTTP error or is bigger
    than settings.max_bytes"""
    try:
        async with (
            asyncio.timeout(settings.fetch_timeout_s),
            httpx.AsyncClient(
                transport=transport,
                follow_redirects=True,
                timeout=settings.fetch_timeout_s,
                headers={"User-Agent": settings.user_agent},
                trust_env=False,
            ) as client,
            client.stream(
                "GET",
                httpx.URL(url).copy_with(fragment=None),
                headers={
                    **({} if etag is None else {"If-None-Match": etag}),
                    **(
                        {}
                        if last_modified is None
                        else {"If-Modified-Since": last_modified}
                    ),
                },
            ) as response,
        ):
            if response.is_error:
                raise SourceUnreadable(f"{url} answered HTTP {response.status_code}")
            content = bytearray()
            async for chunk in response.aiter_bytes():
                content += chunk
                if len(content) > settings.max_bytes:
                    raise SourceUnreadable(
                        f"{url} is bigger than {settings.max_bytes} bytes"
                    )
            return Downloaded(
                final_url=str(response.url),
                status=response.status_code,
                media_type=response.headers.get("content-type", "")
                .split(";")[0]
                .strip()
                .lower(),
                content=bytes(content),
                etag=response.headers.get("etag"),
                last_modified=response.headers.get("last-modified"),
            )
    except TimeoutError:
        raise SourceUnreadable(
            f"{url} took longer than {settings.fetch_timeout_s} seconds"
        ) from None
    except httpx.InvalidURL as error:
        raise SourceUnreadable(f"{url} isn't a valid address: {error}") from error
    except httpx.HTTPError as error:
        raise SourceUnreadable(
            f"{url} could not be fetched: {error or type(error).__name__}"
        ) from error
