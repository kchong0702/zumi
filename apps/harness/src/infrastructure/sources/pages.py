import re
from importlib.metadata import version

import trafilatura
from lxml.html import HtmlElement
from trafilatura.utils import load_html

from src.infrastructure.persistence import SourceKind
from src.infrastructure.sources.lines import file_lines, flat, sentences
from src.infrastructure.sources.types import Extracted
from src.infrastructure.sources.urls import DOI

_TEX = "application/x-tex"
"""The encoding MathML annotations name their LaTeX with"""


def _replace(element: HtmlElement, text: str) -> None:
    """Puts a span holding text where element was"""
    span = element.makeelement("span")
    span.text = text
    span.tail = element.tail
    parent = element.getparent()
    if parent is not None:
        parent.replace(element, span)


def _with_latex(page: HtmlElement) -> HtmlElement:
    """page with each MathML or MathJax formula whose LaTeX it holds written as $LaTeX$,
    or $$LaTeX$$ when displayed, in place of its rendering"""
    for math in page.xpath("//*[local-name()='math']"):
        latex = math.get("alttext") or "".join(
            math.xpath(f".//*[local-name()='annotation'][@encoding='{_TEX}']/text()")
        )
        if not latex.strip():
            continue
        rendering = next(
            iter(math.xpath("ancestor::*[contains(@class, 'katex')][last()]")), math
        )
        displayed = math.get("display") == "block" or bool(
            math.xpath("ancestor::*[contains(@class, 'katex-display')]")
        )
        _replace(
            rendering, f"$${latex.strip()}$$" if displayed else f"${latex.strip()}$"
        )
    for script in page.xpath("//script[starts-with(@type, 'math/tex')]"):
        latex = (script.text or "").strip()
        _replace(
            script,
            f"$${latex}$$"
            if "mode=display" in script.get("type", "")
            else f"${latex}$",
        )
    return page


def _page_doi(page: HtmlElement) -> str | None:
    """The DOI page's citation_doi meta tag names, with any doi: or doi.org prefix
    taken off, none when it names none"""
    for named in page.xpath("//meta[@name='citation_doi']/@content"):
        doi = re.sub(r"^(?:doi:|https?://(?:dx\.)?doi\.org/)", "", named.strip())
        if DOI.match(doi):
            return doi
    return None


def page_lines(content: bytes, url: str, split_chars: int) -> Extracted:
    """The text of the HTML page at url with its formulas as LaTeX, split into
    sentences, table rows and code lines, splitting at most split_chars characters
    into sentences at once"""
    extractor = (
        f"trafilatura {version('trafilatura')}, pysbd {version('pysbd')}, "
        f"split_chars {split_chars}"
    )
    loaded = load_html(content)
    if loaded is None:
        return Extracted(kind=SourceKind.page, lines=(), extractor=extractor)
    doi = _page_doi(loaded)
    page = _with_latex(loaded)
    found = trafilatura.bare_extraction(
        page,
        url=url,
        include_tables=True,
        include_comments=False,
        include_formatting=False,
        include_links=False,
        include_images=False,
        with_metadata=True,
    )
    lines: list[str] = []
    body = None if found is None else found.body
    for lb in [] if body is None else body.iter("lb"):
        lb.tail = "\n" + (lb.tail or "")
    for block in [] if body is None else body:
        if block.tag == "table":
            lines.extend(
                row
                for row in (
                    " | ".join(flat(" ".join(cell.itertext())) for cell in tr)
                    for tr in block.iter("row")
                )
                if row.strip(" |")
            )
        elif block.tag == "code":
            lines.extend(file_lines("".join(block.itertext())))
        elif block.tag == "list":
            for item in block.findall("item"):
                lines.extend(sentences(" ".join(item.itertext()), split_chars))
        else:
            lines.extend(sentences(" ".join(block.itertext()), split_chars))
    return Extracted(
        kind=SourceKind.page,
        lines=tuple(lines),
        extractor=extractor,
        title=None if found is None else found.title,
        doi=doi,
    )
