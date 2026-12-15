import json
import re
from typing import Any, Literal
from urllib.parse import quote, urlencode

import httpx
import lxml.html
from pydantic import ValidationError

from src.core.config import SourcesSettings
from src.infrastructure.persistence import SourceRead
from src.infrastructure.sources.errors import SourceUnreadable
from src.infrastructure.sources.fetch import download
from src.infrastructure.sources.lines import flat
from src.infrastructure.sources.types import FoundImage

MEDIA = "media"
"""The wiki folder images are saved in"""

IMAGE_ID = re.compile(r"\bimg_[0-9a-f]{12}\b")
"""A saved image's id, img_ and the first 12 hex digits of its file's SHA-256, which
names its file in the wiki"""

IMAGE_TYPES = {
    "image/gif": "gif",
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/webp": "webp",
    "image/svg+xml": "svg",
}
"""The media types of the images a note may show, with the extension each is saved
with"""

_COMMONS_FIELDS = {
    "action": "query",
    "format": "json",
    "formatversion": "2",
    "prop": "imageinfo",
    "iiprop": "url|mime|extmetadata",
    "iiextmetadatafilter": "Artist|LicenseShortName|ObjectName",
}
"""What Commons' API is asked for each file: its addresses, media type, title,
author and licence"""

_OPENVERSE_LICENCES = {"cc0": "CC0", "pdm": "Public Domain Mark"}
"""Openverse's licences that aren't CC with the licence's code"""

_ESCAPED = re.compile(r"([\\`*_\[\]<>|$%~])")
"""The characters a Source line escapes in what a library wrote, so markdown shows
them as written"""


def _text(html: str) -> str:
    """The text of a fragment of HTML, on one line"""
    return flat(lxml.html.fragment_fromstring(html, create_parent="div").text_content())


async def _answer(
    url: str,
    fields: dict[str, str],
    settings: SourcesSettings,
    transport: httpx.AsyncBaseTransport,
) -> Any:
    """The JSON an image library's API answers url with fields with"""
    downloaded = await download(f"{url}?{urlencode(fields)}", settings, transport)
    try:
        return json.loads(downloaded.content)
    except ValueError as error:
        raise SourceUnreadable(f"{url} answered with no JSON") from error


def _commons_image(page: Any) -> FoundImage:
    """A file of a Commons API answer"""
    info = page["imageinfo"][0]
    meta = info.get("extmetadata", {})
    named = {
        field: _text(meta[field]["value"]) or None
        for field in ("Artist", "LicenseShortName", "ObjectName")
        if field in meta
    }
    return FoundImage(
        library="commons",
        image=page["title"],
        title=named.get("ObjectName") or page["title"].removeprefix("File:"),
        author=named.get("Artist"),
        licence=named.get("LicenseShortName"),
        page_url=info["descriptionurl"],
        file_url=info["url"],
        media_type=info.get("mime"),
    )


def _openverse_image(result: Any) -> FoundImage:
    """An image of an Openverse API answer"""
    licence = result.get("license")
    return FoundImage(
        library="openverse",
        image=result["id"],
        title=result.get("title") or result["id"],
        author=result.get("creator") or None,
        licence=None
        if not licence
        else " ".join(
            filter(
                None,
                (
                    _OPENVERSE_LICENCES.get(licence, f"CC {licence.upper()}"),
                    result.get("license_version"),
                ),
            )
        ),
        page_url=result["foreign_landing_url"],
        file_url=result["url"],
        media_type=None
        if not result.get("filetype")
        else f"image/{result['filetype']}",
    )


async def _commons(
    fields: dict[str, str],
    settings: SourcesSettings,
    transport: httpx.AsyncBaseTransport,
) -> list[FoundImage]:
    """The files Commons' API answers fields with, in its search's order"""
    answer = await _answer(
        settings.commons_url, {**_COMMONS_FIELDS, **fields}, settings, transport
    )
    if "error" in answer:
        raise SourceUnreadable(f"Wikimedia Commons answered: {answer['error']['info']}")
    pages = sorted(
        answer.get("query", {}).get("pages", []), key=lambda page: page.get("index", 0)
    )
    return [_commons_image(page) for page in pages if "imageinfo" in page]


async def find_images(
    library: Literal["commons", "openverse"],
    query: str,
    gif: bool,
    settings: SourcesSettings,
    transport: httpx.AsyncBaseTransport,
) -> list[FoundImage]:
    """The images library finds for query, only GIFs when gif, at most
    settings.image_results; raises SourceUnreadable when it can't be searched"""
    try:
        if library == "commons":
            return await _commons(
                {
                    "generator": "search",
                    "gsrnamespace": "6",
                    "gsrsearch": f"{query} filemime:image/gif" if gif else query,
                    "gsrlimit": str(settings.image_results),
                },
                settings,
                transport,
            )
        answer = await _answer(
            settings.openverse_url,
            {
                "q": query,
                "page_size": str(settings.image_results),
                **({"extension": "gif"} if gif else {}),
            },
            settings,
            transport,
        )
        return [_openverse_image(result) for result in answer["results"]]
    except (KeyError, IndexError, TypeError, AttributeError, ValidationError) as error:
        raise SourceUnreadable(
            f"{library} answered in a form that can't be read"
        ) from error


async def describe_image(
    library: Literal["commons", "openverse"],
    image: str,
    settings: SourcesSettings,
    transport: httpx.AsyncBaseTransport,
) -> FoundImage:
    """The image whose id in library is image, as library describes it now; raises
    SourceUnreadable when it has none"""
    try:
        if library == "commons":
            found = (
                []
                if "|" in image
                else await _commons({"titles": image}, settings, transport)
            )
            if not found:
                raise SourceUnreadable(f"Wikimedia Commons has no file {image}")
            return found[0]
        return _openverse_image(
            await _answer(
                f"{settings.openverse_url}{quote(image, safe='')}/",
                {},
                settings,
                transport,
            )
        )
    except (KeyError, IndexError, TypeError, AttributeError, ValidationError) as error:
        raise SourceUnreadable(
            f"{library} answered in a form that can't be read"
        ) from error


def _escaped(text: str) -> str:
    """text a library wrote, escaped so markdown shows it as written"""
    return _ESCAPED.sub(r"\\\1", text)


def source_line(read: SourceRead) -> str:
    """The line a note shows under the image read saved: its title linking the page
    that describes it, its author and its licence"""
    link = quote(read.url, safe=":/?#[]@!$&'*+,;=%~")
    return "Source: " + ", ".join(
        [
            f"[{_escaped(read.title or read.url)}]({link})",
            *([] if read.author is None else [f"by {_escaped(read.author)}"]),
            *([] if read.licence is None else [_escaped(read.licence)]),
        ]
    )
