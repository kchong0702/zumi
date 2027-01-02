import pytest

from src.infrastructure.sources import SourceUnreadable, canonical, links
from src.infrastructure.sources.urls import address_doi, public_address


def test_canonical_drops_the_fragment_user_default_port_and_tracking_parameters():
    assert (
        canonical("HTTPS://me@Example.org:443/pods?b=2&utm_source=x&fbclid=1&a=1#top")
        == "https://example.org/pods?a=1&b=2"
    )
    assert canonical("http://example.org") == "http://example.org/"
    assert canonical("http://example.org:8080/x") == "http://example.org:8080/x"


def test_a_public_address_drops_only_the_user_and_tracking_parameters():
    assert (
        public_address(
            "HTTPS://me:secret@Example.org:443/pods?b=2&utm_source=x&fbclid=1&a=1#top"
        )
        == "https://Example.org:443/pods?b=2&a=1#top"
    )
    assert public_address(f"asset:{'a' * 64}") == f"asset:{'a' * 64}"


def test_canonical_keeps_parameters_that_only_look_like_tracking_ones():
    assert canonical("https://example.org/?gallery=1") != canonical(
        "https://example.org/?gallery=2"
    )
    assert canonical("https://example.org/?source=a&cid=7") == (
        "https://example.org/?cid=7&source=a"
    )


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.org/x",
        "http://[server-ip]:8080/api",
        "http:///x",
        "pods",
        f"asset:{'A' * 64}",
        f"asset:{'a' * 63}",
    ],
)
def test_canonical_refuses_addresses_that_are_not_valid_http(url: str):
    with pytest.raises(SourceUnreadable):
        canonical(url)


def test_links_skips_placeholders_it_cannot_read():
    assert links(
        "How do I call http://[server-ip]:8080/api? See https://example.org/a?utm_id=1."
    ) == {"https://example.org/a"}


@pytest.mark.parametrize(
    ("url", "doi"),
    [
        (
            "https://doi.org/10.1016/S0140-6736(97)11096-0",
            "10.1016/S0140-6736(97)11096-0",
        ),
        ("http://dx.doi.org/10.1000%2Fpods?x=1#top", "10.1000/pods"),
        ("https://www.doi.org/10.1000/pods", "10.1000/pods"),
        ("https://doi.org/", None),
        ("https://doi.org/abc/10.1000/pods", None),
        ("https://example.org/doi/10.1000/pods", None),
    ],
)
def test_address_doi_reads_the_doi_a_doi_org_address_names(url: str, doi: str | None):
    assert address_doi(url) == doi


def test_an_asset_reference_is_its_own_canonical_form_and_counts_as_a_link():
    asset = f"asset:{'a1' * 32}"

    assert canonical(f" {asset} ") == asset
    assert links(f"Summarise {asset}, then https://example.org/pods.") == {
        asset,
        "https://example.org/pods",
    }
    assert links(f"Summarise this.\n\n[slides [1].pdf]({asset})") == {asset}
    assert links(f"asset:{'a1' * 33} and xasset:{'b' * 64}") == set()
