import re
from urllib.parse import (
    parse_qs,
    parse_qsl,
    unquote,
    unquote_plus,
    urlencode,
    urlsplit,
    urlunsplit,
)

from src.infrastructure.sources.errors import SourceUnreadable

_LINK = re.compile(r"https?://[^\s<>\"'`]+", re.IGNORECASE)
"""A link written in text"""

_ASSET = re.compile(r"(?<![\w.-])asset:([0-9a-f]{64})(?!\w)")
"""A reference to a file the user uploaded, holding its SHA-256"""

_ARXIV = re.compile(
    r"^/(?:abs|pdf|html)/(?P<id>(?:\d{4}\.\d{4,5}|[a-z.-]+/\d{7})(?:v\d+)?)(?:\.pdf)?/?$",
    re.IGNORECASE,
)
"""The path of an arXiv paper's abstract, PDF or HTML page, holding its id"""

_TRACKERS = frozenset(
    {"fbclid", "gclid", "dclid", "gbraid", "wbraid", "msclkid", "yclid", "igshid"}
    | {"mc_cid", "mc_eid", "_ga", "_gl"}
)
"""Query parameters that only track a click, dropped with every utm_* one"""

_DEFAULT_PORTS = {"http": 80, "https": 443}
"""The port each scheme uses when an address names none"""

_GITHUB_BLOB = re.compile(r"^/(?P<repo>[^/]+/[^/]+)/blob/(?P<path>.+)$")
"""The path of a file's page on GitHub"""

DOI = re.compile(r"^10\.\d{4,9}/\S+$")
"""A DOI: 10., its registrant's digits, a slash and the item's suffix"""

_COMMIT = re.compile(r"[0-9a-f]{40}/")
"""A GitHub file's path from its commit, which names the commit in full"""


def upload_sha256(url: str) -> str | None:
    """The SHA-256 of the uploaded file url refers to as asset:<sha256>, none for
    another address"""
    found = _ASSET.fullmatch(url.strip())
    return found.group(1) if found else None


def _tracks(key: str) -> bool:
    """Whether the query parameter key only tracks a click"""
    return key.lower().startswith("utm_") or key.lower() in _TRACKERS


def public_address(url: str) -> str:
    """url without its user and tracking parameters, the rest as given; raises
    SourceUnreadable for one that isn't a valid address"""
    try:
        parts = urlsplit(url)
    except ValueError as error:
        raise SourceUnreadable(f"{url} is not a valid address") from error
    return urlunsplit(
        parts._replace(
            netloc=parts.netloc.rpartition("@")[2],
            query="&".join(
                pair
                for pair in parts.query.split("&")
                if not _tracks(unquote_plus(pair.partition("=")[0]))
            ),
        )
    )


def canonical(url: str) -> str:
    """url without its fragment, user, default port and tracking parameters, its query
    sorted, or an uploaded file's reference as it is; raises SourceUnreadable for one
    that is neither a valid http(s) address nor such a reference"""
    if upload_sha256(url) is not None:
        return url.strip()
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError as error:
        raise SourceUnreadable(f"{url} is not a valid address") from error
    scheme = parts.scheme.lower()
    if scheme not in _DEFAULT_PORTS or not parts.hostname:
        raise SourceUnreadable(f"{url} is not an http or https address")
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    query = sorted(
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if not _tracks(key)
    )
    return urlunsplit(
        (
            scheme,
            host if port in (None, _DEFAULT_PORTS[scheme]) else f"{host}:{port}",
            parts.path or "/",
            urlencode(query),
            "",
        )
    )


def links(text: str) -> set[str]:
    """The canonical addresses of the links and the references to uploaded files
    written in text"""
    found = {f"asset:{sha256}" for sha256 in _ASSET.findall(text)}
    for link in _LINK.findall(text):
        try:
            found.add(canonical(link.rstrip(".,;:!?)]}")))
        except SourceUnreadable:
            continue
    return found


def youtube_video(url: str) -> str | None:
    """The id of the YouTube video url shows, none for another address"""
    parts = urlsplit(url)
    host = (parts.hostname or "").removeprefix("www.").removeprefix("m.")
    if host == "youtu.be":
        return parts.path.strip("/") or None
    if host != "youtube.com":
        return None
    if parts.path == "/watch":
        return next(iter(parse_qs(parts.query).get("v", [])), None)
    found = re.match(r"^/(?:shorts|embed|live)/([\w-]+)", parts.path)
    return found.group(1) if found else None


def arxiv_paper(url: str) -> str | None:
    """The id of the arXiv paper url shows, with its version when it names one"""
    parts = urlsplit(url)
    if (parts.hostname or "").removeprefix("www.") != "arxiv.org":
        return None
    found = _ARXIV.match(parts.path)
    return found.group("id") if found else None


def github_raw(url: str) -> str | None:
    """The address of the raw file whose GitHub page url is, none for another
    address"""
    parts = urlsplit(url)
    if (parts.hostname or "").removeprefix("www.") != "github.com":
        return None
    found = _GITHUB_BLOB.match(parts.path)
    if found is None:
        return None
    return (
        f"https://raw.githubusercontent.com/{found.group('repo')}/{found.group('path')}"
    )


def address_doi(url: str) -> str | None:
    """The DOI a doi.org address names in its path, none for another address"""
    parts = urlsplit(url)
    if (parts.hostname or "").removeprefix("www.") not in ("doi.org", "dx.doi.org"):
        return None
    doi = unquote(parts.path).removeprefix("/")
    return doi if DOI.match(doi) else None


def pinned(url: str) -> bool:
    """Whether url names a version of its source that never changes: an uploaded
    file, an arXiv paper's version or a GitHub file at a commit"""
    if upload_sha256(url) is not None:
        return True
    paper = arxiv_paper(url)
    if paper is not None:
        return re.search(r"v\d+$", paper) is not None
    parts = urlsplit(url)
    found = _GITHUB_BLOB.match(parts.path)
    return (
        (parts.hostname or "").removeprefix("www.") == "github.com"
        and found is not None
        and _COMMIT.match(found.group("path")) is not None
    )
