from deepagents import FilesystemPermission
from deepagents.backends.utils import validate_path
from wcmatch.glob import BRACE, DOTGLOB, GLOBSTAR, globmatch

WIKI_PERMISSIONS = [
    FilesystemPermission(
        operations=["read", "write"],
        paths=["/wiki/**/.*", "/wiki/**/.*/**"],
        mode="deny",
    ),
    FilesystemPermission(
        operations=["write"],
        paths=[
            "/wiki/[sS][oO][uU][rR][cC][eE][sS]",
            "/wiki/[sS][oO][uU][rR][cC][eE][sS]/**",
            "/wiki/**/*.[sS][vV][gG]",
        ],
        mode="deny",
    ),
    FilesystemPermission(
        operations=["write"],
        paths=[
            "/wiki/[eE][xX][pP][eE][rR][iI][mM][eE][nN][tT][sS]",
            "/wiki/[eE][xX][pP][eE][rR][iI][mM][eE][nN][tT][sS]/**",
        ],
        mode="deny",
    ),
    FilesystemPermission(operations=["write"], paths=["/wiki/*/**"]),
]
"""What an agent may do in the wiki checkout at /wiki/: read and write no dot path,
write nothing in sources/ or experiments/ and no .svg file, in any case, nor a file
at /wiki/ itself, and write the rest"""


def wiki_writable(page: str) -> bool:
    """Whether an agent may write page, a path from the wiki's root, at that path"""
    path = f"/wiki/{page}"
    try:
        normal = validate_path(path) == path
    except ValueError:
        return False
    if not normal:
        return False
    rule = next(
        (
            rule
            for rule in WIKI_PERMISSIONS
            if "write" in rule.operations
            and globmatch(path, rule.paths, flags=BRACE | GLOBSTAR | DOTGLOB)
        ),
        None,
    )
    return rule is None or rule.mode == "allow"
