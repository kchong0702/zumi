import pytest

from src.infrastructure.sources import SourceUnreadable, canonical, links


def test_canonical_drops_the_fragment_user_default_port_and_tracking_parameters():
    assert (
        canonical("HTTPS://me@Example.org:443/pods?b=2&utm_source=x&fbclid=1&a=1#top")
        == "https://example.org/pods?a=1&b=2"
    )
    assert canonical("http://example.org") == "http://example.org/"
    assert canonical("http://example.org:8080/x") == "http://example.org:8080/x"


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


def test_an_asset_reference_is_its_own_canonical_form_and_counts_as_a_link():
    asset = f"asset:{'a1' * 32}"

    assert canonical(f" {asset} ") == asset
    assert links(f"Summarise {asset}, then https://example.org/pods.") == {
        asset,
        "https://example.org/pods",
    }
    assert links(f"asset:{'a1' * 33} and xasset:{'b' * 64}") == set()
