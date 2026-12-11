import os
from pathlib import Path

import pytest

from src.infrastructure.wiki import PageHit, search


def _wiki(tmp_path: Path) -> Path:
    root = tmp_path / "wiki"
    (root / "k8s").mkdir(parents=True)
    (root / ".git").mkdir()
    (root / "k8s/pods.md").write_text(
        "# Pods\n\nA pod runs containers on a [[Nodes|node]].\n"
    )
    (root / "k8s/nodes.md").write_text("# Nodes\n\nA node is a machine.\n")
    (root / "argocd.md").write_text(
        "# ArgoCD\n\nSyncs a pod spec from git. See [[k8s/pods#Spec]].\n"
    )
    (root / ".git/pod.md").write_text("a pod outside the wiki\n")
    return root


def test_search_finds_pages_with_every_word_and_their_links(tmp_path: Path):
    root = _wiki(tmp_path)

    hits = search(tmp_path / "index.sqlite", root, "pod containers", 10)

    assert hits == [
        PageHit(
            path="k8s/pods.md",
            snippet="# Pods\n\nA [pod] runs [containers] on a [[Nodes|node]].\n",
            links=("Nodes",),
            linked_from=("argocd.md",),
        )
    ]


def test_search_sees_pages_changed_since_the_last_search(tmp_path: Path):
    root = _wiki(tmp_path)
    index = tmp_path / "index.sqlite"
    assert [hit.path for hit in search(index, root, "machine", 10)] == ["k8s/nodes.md"]

    (root / "k8s/nodes.md").unlink()
    (root / "k8s/vms.md").write_text("A VM is a machine too.\n")

    assert [hit.path for hit in search(index, root, "machine", 10)] == ["k8s/vms.md"]


def test_a_lost_index_rebuilds(tmp_path: Path):
    root = _wiki(tmp_path)
    index = tmp_path / "index.sqlite"
    found = search(index, root, "pod", 10)

    index.unlink()

    assert search(index, root, "pod", 10) == found
    assert index.exists()


def test_an_unreadable_index_rebuilds(tmp_path: Path):
    root = _wiki(tmp_path)
    index = tmp_path / "index.sqlite"
    found = search(index, root, "pod", 10)

    index.write_bytes(b"not a database" * 100)

    assert search(index, root, "pod", 10) == found


def test_search_takes_any_text_as_words(tmp_path: Path):
    root = _wiki(tmp_path)

    assert search(tmp_path / "index.sqlite", root, 'pod" OR "node', 10) == []
    assert search(tmp_path / "index.sqlite", root, "  ", 10) == []


def test_search_never_follows_a_link_out_of_the_wiki(tmp_path: Path):
    root = _wiki(tmp_path)
    (tmp_path / "secret.txt").write_text("a pod secret\n")
    (root / "k8s/secret.md").symlink_to(tmp_path / "secret.txt")

    hits = search(tmp_path / "index.sqlite", root, "secret", 10)

    assert hits == []


def test_search_leaves_out_a_page_whose_name_isnt_utf8(tmp_path: Path):
    root = _wiki(tmp_path)
    try:
        (root / os.fsdecode(b"caf\xe9.md")).write_text("A latte pod.\n")
    except OSError:
        pytest.skip("this filesystem refuses a file name that isn't UTF-8")
    index = tmp_path / "index.sqlite"
    left_out = search(index, root, "latte", 10)
    (root / "caf\\xe9.md").write_text("An espresso pod.\n")

    assert left_out == []
    assert [hit.path for hit in search(index, root, "espresso", 10)] == ["caf\\xe9.md"]
